"""Parse and deterministically check composition drafts and their filled plans."""

from __future__ import annotations

from collections import deque
from pathlib import Path

from pydantic import ValidationError

from ..catalog import Catalog
from ..io import MAX_DOCUMENT, SynapsyError, parse_json, read_text
from ..models import BlueprintPlan, CompositionDraft


def _unfence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        first, _, rest = text.partition("\n")
        if first.strip() in {"```", "```json"} and rest.rstrip().endswith("```"):
            text = rest.rstrip()[:-3].strip()
    if len(text.encode()) > MAX_DOCUMENT:
        raise SynapsyError("Composition document exceeds 4 MiB")
    return text


def _locations(exc: ValidationError) -> str:
    # Pydantic's ordinary rendering includes input values (possibly secrets).
    return "; ".join(
        "/" + "/".join(map(str, error["loc"])) + ": " + error["type"]
        for error in exc.errors(include_input=False)[:30]
    )


def parse_draft(text: str) -> CompositionDraft:
    try:
        return CompositionDraft.model_validate(parse_json(_unfence(text)))
    except ValidationError as exc:
        raise SynapsyError("Invalid composition draft: " + _locations(exc)) from exc


def load_composition(path: Path) -> BlueprintPlan | CompositionDraft:
    """Read either a reviewed draft (synapsy.draft.v1) or a full plan (synapsy.plan.v1)."""
    text = read_text(path)
    value = parse_json(_unfence(text))
    if isinstance(value, dict) and "draft_version" in value:
        return parse_draft(text)
    from .planning import parse_plan

    return parse_plan(text)


def check_draft(draft: CompositionDraft, catalog: Catalog) -> list[str]:
    """Catalog and topology problems in a draft, each prefixed with its JSON location."""
    problems = []
    selected = {}
    for index, selection in enumerate(draft.selections):
        where = f"/selections/{index}"
        entry = catalog.find(selection.kind, selection.id)
        if entry is None:
            problems.append(f"{where}/id: no {selection.kind} named {selection.id} in the catalog")
            continue
        if selection.version != entry.version:
            expected = entry.version or "empty (the id carries the API version)"
            problems.append(f"{where}/version: catalog version of {entry.id} is {expected}")
        key = (selection.kind, entry.id)
        if key in selected:
            problems.append(f"{where}: {entry.id} is selected more than once")
        selected[key] = entry
    blocks = {identifier for kind, identifier in selected if kind == "block"}
    workflow_motifs = {
        entry.metadata["uses"]: entry
        for (kind, _), entry in selected.items()
        if kind == "motif" and entry.metadata.get("motif_kind") == "workflow"
    }
    steps = {}
    for index, step in enumerate(draft.topology.steps):
        where = f"/topology/steps/{index}"
        if step.id in steps:
            problems.append(f"{where}/id: step {step.id} is declared more than once")
        steps[step.id] = step
        if step.implementation == "block" and step.uses not in blocks:
            problems.append(f"{where}/uses: block steps use a selected block id")
        elif step.implementation == "motif" and step.uses not in workflow_motifs:
            problems.append(f"{where}/uses: motif steps use a selected workflow motif (id@version)")
        elif step.implementation == "handler" and step.uses is not None:
            problems.append(f"{where}/uses: handler steps are blueprint code; use null")
    for index, step in enumerate(draft.topology.steps):
        for parent in step.needs:
            if parent not in steps or parent == step.id:
                problems.append(f"/topology/steps/{index}/needs: unknown dependency {parent}")
    pending = {identifier: set(step.needs) & set(steps) for identifier, step in steps.items()}
    ready = deque(identifier for identifier, parents in pending.items() if not parents)
    visited = set()
    while ready:
        current = ready.popleft()
        visited.add(current)
        for identifier, parents in pending.items():
            if current in parents:
                parents.discard(current)
                if not parents and identifier not in visited:
                    ready.append(identifier)
    if len(visited) != len(steps):
        problems.append("/topology/steps: dependencies contain a cycle")
    bound = {}
    for index, use in enumerate(draft.topology.motifs):
        where = f"/topology/motifs/{index}"
        entry = workflow_motifs.get(use.uses)
        if entry is None:
            problems.append(f"{where}/uses: not a selected workflow motif (id@version)")
            continue
        slots = [slot["slot"] for slot in entry.metadata["graph"]["steps"]]
        if set(use.slots) != set(slots):
            problems.append(f"{where}/slots: bind exactly these slots: {', '.join(slots)}")
        for slot, identifier in use.slots.items():
            step = steps.get(identifier)
            if step is None or step.implementation != "motif" or step.uses != use.uses:
                problems.append(
                    f"{where}/slots/{slot}: bind a topology step implemented by {use.uses}"
                )
            elif identifier in bound:
                problems.append(f"{where}/slots/{slot}: step {identifier} is bound twice")
            bound[identifier] = use.uses
    for index, step in enumerate(draft.topology.steps):
        if step.implementation == "motif" and step.id not in bound:
            problems.append(f"/topology/steps/{index}: motif step is not bound to a motif slot")
    return problems


def check_fill(plan: BlueprintPlan, draft: CompositionDraft) -> list[str]:
    """Differences between a filled plan and the reviewed draft it must preserve."""
    problems = [
        f"/{key}: must keep the explicit {key} constraint"
        for key, expected in draft.constraints.items()
        if getattr(plan, key) != expected
    ]
    authored = {
        step.get("id"): step for step in plan.workflow.get("steps", []) if isinstance(step, dict)
    }
    topology = {step.id: step for step in draft.topology.steps}
    if set(authored) != set(topology):
        problems.append(
            "/workflow/steps: keep exactly the draft's steps: " + ", ".join(sorted(topology))
        )
    blocks = plan.extensions.get("mn.blocks")
    block_steps = blocks.document.get("steps", {}) if blocks else {}
    block_steps = block_steps if isinstance(block_steps, dict) else {}
    motifs = [item for item in plan.workflow.get("motifs", []) if isinstance(item, dict)]
    motif_steps = {
        binding.get("step")
        for item in motifs
        if isinstance(item.get("bindings"), dict)
        for binding in item["bindings"].values()
        if isinstance(binding, dict)
    }
    for identifier, step in topology.items():
        declared = authored.get(identifier, {})
        if "needs" in declared and set(declared["needs"]) != set(step.needs):
            problems.append(f"/workflow/steps/{identifier}/needs: keep the draft's dependencies")
        instance = block_steps.get(identifier)
        if step.implementation == "block":
            if not isinstance(instance, dict) or instance.get("uses") != step.uses:
                problems.append(f"/extensions/mn.blocks/steps/{identifier}: bind {step.uses}")
        elif instance is not None:
            problems.append(f"/extensions/mn.blocks/steps/{identifier}: not a block step")
        if step.implementation != "motif" and identifier in motif_steps:
            problems.append(f"/workflow/motifs: {identifier} is not a motif step in the draft")
    for use in draft.topology.motifs:
        matches = [
            item
            for item in motifs
            if item.get("uses") == use.uses
            and isinstance(item.get("bindings"), dict)
            and all(
                isinstance(item["bindings"].get(slot), dict)
                and item["bindings"][slot].get("step") == step
                for slot, step in use.slots.items()
            )
        ]
        if not matches:
            problems.append(
                f"/workflow/motifs: bind {use.uses} with the draft's slots {dict(use.slots)}"
            )
    return problems
