"""Parse and deterministically check composition drafts and their filled plans."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path

from pydantic import ValidationError

from ..catalog import Catalog
from ..checks.policy import MOTIF, step_policies
from ..io import SynapsyError, json_document, json_text, parse_json, read_text
from ..models import AuthoringOptions, BlueprintPlan, CompositionDraft, Proposal, Topology


def _locations(exc: ValidationError) -> str:
    # Pydantic's ordinary rendering includes input values (possibly secrets).
    return "; ".join(
        "/" + "/".join(map(str, error["loc"])) + ": " + error["type"]
        for error in exc.errors(include_input=False)[:30]
    )


def parse_draft(text: str) -> CompositionDraft:
    try:
        return CompositionDraft.model_validate(parse_json(json_document(text)))
    except ValidationError as exc:
        raise SynapsyError("Invalid composition draft: " + _locations(exc)) from exc


def load_composition(path: Path) -> BlueprintPlan | CompositionDraft:
    """Read either a reviewed draft (synapsy.draft.v1) or a full plan (synapsy.plan.v1)."""
    text = read_text(path)
    value = parse_json(json_document(text))
    if isinstance(value, dict) and "draft_version" in value:
        return parse_draft(text)
    from .planning import parse_plan

    return parse_plan(text)


def check_options(options: AuthoringOptions, catalog: Catalog) -> None:
    known = [entry.id for entry in catalog.of_kind("public_skill")]
    unknown = sorted(set(options.public_skills) - set(known))
    if unknown:
        raise SynapsyError(
            f"Not on the SDK's public skill whitelist: {', '.join(unknown)}. "
            "List it with: synapsy catalog --kind public_skill"
        )


def _check_adaptivity(draft: Proposal, steps: dict) -> list[str]:
    """Run-time changes must be allowed, bounded to declared templates and located."""
    problems = []
    for key in ("dynamic", "auto_fix"):
        allowed, value = getattr(draft.options, key), getattr(draft.topology, key)
        if allowed is False and value is not None:
            problems.append(f"/topology/{key}: the user disabled it; use null")
        elif allowed is True and value is None:
            problems.append(f"/topology/{key}: the user requires it")
    dynamic, auto_fix = draft.topology.dynamic, draft.topology.auto_fix
    declared = [
        (f"/topology/{key}/templates/{index}/id", template.id)
        for key, value in (("dynamic", dynamic), ("auto_fix", auto_fix))
        if value
        for index, template in enumerate(value.templates)
    ]
    seen = set(steps)
    for where, identifier in declared:
        if identifier in seen:
            problems.append(f"{where}: {identifier} is already a step or template")
        seen.add(identifier)
    if dynamic:
        admitted = {template.id for template in dynamic.templates}
        regions = set()
        for index, region in enumerate(dynamic.regions):
            where = f"/topology/dynamic/regions/{index}"
            if region.id in regions:
                problems.append(f"{where}/id: region {region.id} is declared more than once")
            regions.add(region.id)
            if region.controller not in steps:
                problems.append(f"{where}/controller: use a topology step")
            elif steps[region.controller].implementation != "handler":
                problems.append(f"{where}/controller: only a handler step can change the graph")
            if set(region.templates) - admitted:
                problems.append(f"{where}/templates: use declared templates")
            if region.strategy == "checkpoint_fanout":
                if region.exit is not None:
                    problems.append(f"{where}/exit: checkpoint_fanout has no exit; use null")
            elif region.exit not in steps:
                problems.append(f"{where}/exit: replace_path needs the step it returns to")
            elif region.controller not in steps[region.exit].needs:
                problems.append(f"{where}/exit: {region.exit} must need {region.controller}")
    if auto_fix:
        if set(auto_fix.steps) - set(steps):
            problems.append("/topology/auto_fix/steps: use topology steps")
        replaces = {"substitute", "replan"} & set(auto_fix.actions)
        if bool(replaces) != bool(auto_fix.templates):
            problems.append(
                "/topology/auto_fix/templates: declare templates exactly when actions include "
                "substitute or replan"
            )
    return problems


def _check_public_skills(draft: Proposal, selected: dict, declared: set[str]) -> list[str]:
    chosen = {identifier for kind, identifier in selected if kind == "public_skill"}
    problems = [
        f"/selections: public skill {name} is not in options.public_skills"
        for name in sorted(chosen - set(draft.options.public_skills))
    ]
    used = set()
    for index, step in enumerate(draft.topology.steps):
        where = f"/topology/steps/{index}/public_skills"
        if step.public_skills and step.implementation == "block":
            problems.append(f"{where}: a catalog block cannot use a public skill")
        for name in step.public_skills:
            if name not in chosen | declared:
                problems.append(f"{where}: select {name} as a public_skill first")
        used.update(step.public_skills)
    problems += [
        f"/selections: no step uses the public skill {name}" for name in sorted(chosen - used)
    ]
    return problems


def _check_policies(draft: Proposal, selected: dict, existing: Topology | None) -> list[str]:
    """Only a handler step can follow a policy, and its worker needs the component."""
    declared = {step.id for step in existing.steps if step.policy} if existing else set()
    problems = []
    for index, step in enumerate(draft.topology.steps):
        where = f"/topology/steps/{index}/policy"
        if step.policy and step.implementation != "handler":
            problems.append(f"{where}: only a handler step can follow a policy")
        elif step.policy and ("motif", MOTIF) not in selected and not declared:
            problems.append(f"{where}: select the motif {MOTIF}")
    return problems


def check_draft(
    draft: Proposal,
    catalog: Catalog,
    *,
    existing: Topology | None = None,
    declared_skills: set[str] = frozenset(),
) -> list[str]:
    """Catalog and topology problems in a draft, each prefixed with its JSON location.

    An update may keep using the components of the ``existing`` topology, and the public
    skills the blueprint already declares, without selecting them again.
    """
    problems = []
    selected = {}
    for index, selection in enumerate(draft.selections):
        where = f"/selections/{index}"
        entry = catalog.find(selection.kind, selection.id)
        if entry is None:
            problems.append(f"{where}/id: no {selection.kind} named {selection.id} in the catalog")
            continue
        if "unpublished" in entry.metadata:
            problems.append(f"{where}/id: {entry.id} is not published yet; select another one")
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
    for step in existing.steps if existing else []:
        if step.implementation == "block":
            blocks.add(step.uses)
        elif step.implementation == "motif":
            entry = catalog.find("motif", step.uses.rpartition("@")[0])
            if entry and entry.metadata["uses"] == step.uses:
                workflow_motifs[step.uses] = entry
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
    return (
        problems
        + _check_adaptivity(draft, steps)
        + _check_public_skills(draft, selected, set(declared_skills))
        + _check_policies(draft, selected, existing)
    )


def _fill_adaptivity(plan: BlueprintPlan, draft: Proposal) -> list[str]:
    problems = []
    for key in ("dynamic", "auto_fix"):
        value = plan.workflow.get(key)
        enabled = isinstance(value, dict) and value.get("enabled") is True
        expected = getattr(draft.topology, key)
        if enabled != (expected is not None):
            verb = "enable" if expected else "omit"
            problems.append(f"/workflow/{key}: {verb} it, as in the draft")
        if not enabled or expected is None:
            continue
        templates = value.get("templates") or {}
        if set(templates) != {item.id for item in expected.templates}:
            problems.append(f"/workflow/{key}/templates: keep exactly the draft's templates")
        if key == "auto_fix":
            for field in ("actions", "steps"):
                if set(value.get(field) or []) != set(getattr(expected, field)):
                    problems.append(f"/workflow/auto_fix/{field}: keep the draft's {field}")
            continue
        regions = value.get("regions")
        regions = regions if isinstance(regions, list) else []
        filled = {
            json_text({k: r.get(k) for k in ("id", "strategy", "controller", "exit")})
            + json_text(sorted(map(str, r.get("templates") or [])))
            for r in regions
            if isinstance(r, dict)
        }
        wanted = {
            json_text(r.model_dump(include={"id", "strategy", "controller", "exit"}))
            + json_text(sorted(r.templates))
            for r in expected.regions
        }
        if filled != wanted:
            problems.append("/workflow/dynamic/regions: keep exactly the draft's regions")
    return problems


def _fill_public_skills(
    plan: BlueprintPlan, draft: Proposal, catalog: Catalog, before: BlueprintPlan | None
) -> list[str]:
    """Only the selected skills and the packages they were reviewed with may be declared.

    Records an existing blueprint already had may stay as they were, or go.
    """
    earlier = before.dependencies if before else {}
    wanted, packages = {}, {}
    for selection in draft.selections:
        entry = catalog.find(selection.kind, selection.id)
        if selection.kind == "public_skill" and entry:
            wanted[entry.id] = entry.metadata["dependency"]
            packages.update((item["name"], item) for item in entry.metadata["requires"])
    records = plan.dependencies.get("skills")
    records = [
        item
        for item in records or []
        if isinstance(item, dict)
        and not (
            item.get("name") not in {**wanted, **packages} and item in earlier.get("skills", [])
        )
    ]
    problems = []
    for kind, expected in (("agent_skill", wanted), ("npm", packages)):
        declared = {item.get("name"): item for item in records if item.get("type") == kind}
        for name in sorted(set(map(str, declared)) - set(expected)):
            problems.append(f"/dependencies/skills: {kind} {name} is not part of the draft")
        for name, record in expected.items():
            # The author decides the air-gapped value; the rest is what was reviewed.
            found = {k: v for k, v in declared.get(name, {}).items() if k != "air-gapped"}
            if found != record:
                problems.append(
                    "/dependencies/skills: add exactly " + json.dumps(record, sort_keys=True)
                )
    dynamic = plan.dependencies.get("dynamic_skills")
    if (
        isinstance(dynamic, dict)
        and dynamic.get("enabled") is not False
        and dynamic != earlier.get("dynamic_skills")
    ):
        problems.append(
            "/dependencies/dynamic_skills: remove it; only a compiled Wasm step can load skills "
            "while it runs, so declare the draft's skills under skills"
        )
    return problems


def _fill_policies(plan: BlueprintPlan, draft: Proposal) -> list[str]:
    try:
        followed = step_policies(plan.workflow, plan.execution)
    except (AttributeError, KeyError, TypeError):
        return []  # The schema findings say what is wrong with these documents.
    problems = []
    for step in draft.topology.steps:
        expected, found = step.policy.name if step.policy else None, followed.get(step.id)
        if expected == found:
            continue
        if expected:
            problems.append(
                f"/workflow/steps/{step.id}: set run.with.policy to {expected} and select "
                f"{MOTIF}@1 in the motifs of its worker, as in the draft"
            )
        else:
            problems.append(f"/workflow/steps/{step.id}: the draft has no policy for this step")
    return problems


def check_fill(
    plan: BlueprintPlan,
    draft: Proposal,
    catalog: Catalog,
    *,
    before: BlueprintPlan | None = None,
) -> list[str]:
    """Differences between a filled plan and the reviewed draft it must preserve.

    For an update, ``before`` is the blueprint as it was.
    """
    problems = [
        f"/{key}: must keep the explicit {key} constraint"
        for key, expected in draft.constraints.items()
        if getattr(plan, key) != expected
    ]
    authored = {
        step.get("id"): step for step in plan.workflow.get("steps", []) if isinstance(step, dict)
    }
    problems += _fill_adaptivity(plan, draft) + _fill_public_skills(plan, draft, catalog, before)
    problems += _fill_policies(plan, draft)
    edges = [edge for edge in plan.workflow.get("edges", []) if isinstance(edge, dict)]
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
        needs = declared.get("needs")
        if needs is None and edges:
            needs = [edge.get("from") for edge in edges if edge.get("to") == identifier]
        if needs is not None and set(needs) != set(step.needs):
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
