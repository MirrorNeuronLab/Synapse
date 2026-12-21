"""Check workflow motif bindings and handler pins against the selected mn-motifs catalog.

The rules mirror the SDK's motif expansion so that a binding the compiler would
reject is reported statically, with its location, before compilation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..catalog import Catalog, Entry
from ..io import pointer
from ..models import VerificationReport

CHILD_ROUND_OPTIONS = {"max_rounds", "max_steps_per_round", "inputs", "outputs"}


@dataclass
class MotifExpansion:
    """Logical facts the compiler derives from workflow motifs."""

    steps: set[str] = field(default_factory=set)
    edges: list[tuple[str, str]] = field(default_factory=list)


def _motif(
    catalog: Catalog,
    reference: str,
    digest: str,
    kind: str,
    report: VerificationReport,
    path: str,
    location: tuple,
) -> Entry | None:
    identifier, _, version = reference.rpartition("@")
    entry = catalog.find("motif", identifier)
    if entry is None or entry.version != version or entry.metadata.get("motif_kind") != kind:
        report.add(
            "error",
            "motif.unknown",
            "motifs",
            f"No {kind} motif {reference} in the selected mn-motifs catalog",
            path,
            pointer((*location, "uses")),
            "Use an exact uses reference from the motif catalog",
        )
        return None
    if entry.metadata.get("sha256") != digest:
        report.add(
            "error",
            "motif.digest",
            "motifs",
            f"Motif digest does not match the catalog pin for {reference}",
            path,
            pointer((*location, "sha256")),
            "Copy the sha256 from the motif catalog index",
        )
    return entry


def _choice(binding: dict, compiled: bool) -> str | None:
    options = binding.get("options", {})
    cases = options.get("cases")
    if set(options) - {"path", "cases", "join"}:
        return "choice options accept only path, cases and join"
    if not isinstance(options.get("path"), str) or not options["path"]:
        return "choice requires a decision path"
    if not isinstance(cases, list) or not cases:
        return "choice requires at least one case value"
    if len(binding["agents"]) != len(cases) + 1:
        return "choice requires one agent per case followed by a default agent"
    rendered = [repr(value) for value in cases]
    if any(isinstance(value, (dict, list)) for value in cases) or len(set(rendered)) != len(
        rendered
    ):
        return "choice case values must be distinct scalars"
    if compiled and "join" in options:
        return "compiled choice joins inside its logical step; omit options.join"
    if not compiled and not isinstance(options.get("join"), str):
        return "explicit choice requires options.join naming the merge step"
    return None


def _compiled_slot(flow: str, binding: dict, registry: dict[str, Any]) -> str | None:
    agents, options = binding["agents"], binding.get("options", {})
    if flow == "agent" and (len(agents) != 1 or options):
        return "agent slots bind exactly one agent and no options"
    if flow == "parallel" and options:
        return "parallel slots take no options"
    if flow == "fallback" and (len(agents) != 2 or options):
        return "fallback slots bind a primary and a recovery agent and no options"
    if flow == "choice":
        return _choice(binding, compiled=True)
    if flow == "child_rounds":
        if set(options) - CHILD_ROUND_OPTIONS:
            return "child rounds accept max_rounds, max_steps_per_round, inputs and outputs"
        rounds, width = options.get("max_rounds"), options.get("max_steps_per_round")
        if (
            len(agents) < 3
            or type(rounds) is not int
            or not 1 <= rounds <= 20
            or type(width) is not int
            or not 1 <= width <= 128
        ):
            return "child rounds require seed, planner and task agents, max_rounds 1-20 and max_steps_per_round 1-128"
        for identifier in agents[1:]:
            worker = registry.get(identifier)
            if not isinstance(worker, dict) or not any(
                key in worker for key in ("handler", "wit", "block")
            ):
                return f"child worker {identifier} requires a handler, wit or block implementation"
    return None


def _step_run(step: dict, inputs: dict) -> str | None:
    run = step.get("run")
    if not isinstance(run, dict) or set(run) - {"with", "binding"}:
        return "motif steps declare only run.with (and optional run.binding); the motif supplies the implementation"
    if isinstance(step.get("implementation"), dict) and "step_graph" in step["implementation"]:
        return "motif steps cannot also declare an implementation step graph"
    values = run.get("with")
    if not isinstance(values, dict) or set(values) - {"fields", "outputs"}:
        return "motif step run.with accepts only fields and outputs"
    if not isinstance(values.get("outputs"), dict):
        return "motif steps require run.with.outputs mappings"
    fields = values.get("fields", {})
    if not isinstance(fields, dict):
        return "motif step run.with.fields must be an object"
    if set(fields) & set(inputs):
        return "motif step fields repeat a shared motif input"
    return None


def check_motifs(
    workflow: dict,
    execution: dict,
    blocks: dict,
    catalog: Catalog,
    report: VerificationReport,
    workflow_path: str,
) -> MotifExpansion:
    expansion = MotifExpansion()
    instances = workflow.get("motifs", [])
    if not instances:
        return expansion
    compiled = execution.get("mode") == "compiled"
    steps = {step["id"]: step for step in workflow.get("steps", [])}
    registry = execution.get("agents", {}).get("registry", {})
    registry = registry if isinstance(registry, dict) else {}
    authored = {
        (edge.get("from"), edge.get("to"))
        for edge in workflow.get("edges", [])
        if isinstance(edge, dict)
    }
    owned: set[str] = set()

    def fail(code: str, message: str, location: tuple, fix: str = "") -> None:
        report.add("error", code, "motifs", message, workflow_path, pointer(location), fix)

    def own(identifier: str, location: tuple) -> bool:
        if identifier not in steps:
            fail(
                "motif.unknown_step",
                f"Motif binding names an unknown workflow step: {identifier}",
                location,
                "Bind each slot to a declared workflow step",
            )
            return False
        if identifier in owned:
            fail("motif.duplicate_step", f"Step {identifier} has multiple motif bindings", location)
            return False
        owned.add(identifier)
        if identifier in blocks.get("steps", {}):
            fail(
                "motif.block_conflict",
                f"Step {identifier} is bound to both a motif and an mn.blocks instance",
                location,
                "Choose one implementation for the step",
            )
        return True

    for index, instance in enumerate(instances):
        base = ("motifs", index)
        entry = _motif(
            catalog, instance["uses"], instance["sha256"], "workflow", report, workflow_path, base
        )
        if entry is None:
            continue
        graph = entry.metadata["graph"]
        bindings = instance["bindings"]
        slots = [slot["slot"] for slot in graph["steps"]]
        if set(bindings) != set(slots):
            fail(
                "motif.bindings",
                f"{instance['uses']} requires exactly these slot bindings: {', '.join(slots)}",
                (*base, "bindings"),
            )
            continue
        if not compiled:
            explicit = graph.get("explicit")
            if explicit is None:
                fail(
                    "motif.compiled_only",
                    f"{instance['uses']} requires compiled execution",
                    (*base, "uses"),
                )
                continue
            if instance.get("inputs"):
                fail("motif.inputs", "Explicit motifs take no shared inputs", (*base, "inputs"))
            slot = slots[0]
            binding, location = bindings[slot], (*base, "bindings", slot)
            agents = binding["agents"]
            if explicit == "choice":
                problem = _choice(binding, compiled=False)
                if problem:
                    fail("motif.slot", problem, location)
                    continue
                join = binding["options"]["join"]
                edges = [(binding["step"], target) for target in agents]
                edges += [(target, join) for target in agents]
                roles = [binding["step"], *agents, join]
            else:
                if len(agents) != 2 or binding.get("options"):
                    fail(
                        "motif.slot",
                        "explicit fallback binds a recovery step and a merge step and no options",
                        location,
                    )
                    continue
                recovery, join = agents
                edges = [(binding["step"], recovery), (binding["step"], join), (recovery, join)]
                roles = [binding["step"], *agents]
            if len(set(roles)) != len(roles):
                fail("motif.roles", "Explicit motif roles must be distinct steps", location)
                continue
            if all([own(role, location) for role in roles]):
                for edge in edges:
                    if edge in authored:
                        fail(
                            "motif.edge_exists",
                            f"Edge {edge[0]} -> {edge[1]} is generated by the motif; remove the authored edge",
                            ("edges",),
                        )
                expansion.edges.extend(edges)
                expansion.steps.update(roles)
            continue
        inputs = instance.get("inputs", {})
        for slot in graph["steps"]:
            binding = bindings[slot["slot"]]
            location = (*base, "bindings", slot["slot"])
            for agent in binding["agents"]:
                if agent not in registry:
                    fail(
                        "motif.agent",
                        f"Motif agent {agent} is not in execution.agents.registry",
                        (*location, "agents"),
                        "Register an executable worker (handler, wit or block) under that name",
                    )
            problem = _compiled_slot(slot["flow"], binding, registry)
            if problem:
                fail("motif.slot", problem, location)
            if not own(binding["step"], (*location, "step")):
                continue
            expansion.steps.add(binding["step"])
            step_index = list(steps).index(binding["step"])
            problem = _step_run(steps[binding["step"]], inputs)
            if problem:
                fail("motif.step_run", problem, ("steps", step_index, "run"))
            for parent in slot["after"]:
                expansion.edges.append((bindings[parent]["step"], binding["step"]))
    if compiled and "edges" not in workflow and not any("needs" in step for step in steps.values()):
        # The compiler chains authored steps in order before applying motif edges.
        ordered = list(steps)
        expansion.edges.extend(zip(ordered, ordered[1:], strict=False))
    report.metrics["motif_bound_steps"] = len(expansion.steps)
    return expansion


def _selections(execution: dict) -> list[tuple[tuple, Any]]:
    workers = execution.get("workers", {})
    found = [
        (("defaults", "worker", "with", "motifs"), execution.get("defaults", {}).get("worker"))
    ]
    for index, group in enumerate(workers.get("groups", [])):
        found.append((("workers", "groups", index, "with", "motifs"), group))
    for step, worker in workers.get("by_step", {}).items():
        found.append((("workers", "by_step", step, "with", "motifs"), worker))
    return [
        (location, worker["with"]["motifs"])
        for location, worker in found
        if isinstance(worker, dict)
        and isinstance(worker.get("with"), dict)
        and "motifs" in worker["with"]
    ]


def check_handler_motifs(
    dependencies: dict,
    execution: dict,
    catalog: Catalog,
    report: VerificationReport,
    path: str,
    execution_path: str,
) -> None:
    declared = set()
    for index, record in enumerate(dependencies.get("motifs", [])):
        location = ("motifs", index)
        if record["uses"] in declared:
            report.add(
                "error",
                "motif.duplicate",
                "motifs",
                f"Handler motif is pinned more than once: {record['uses']}",
                path,
                pointer(location),
            )
        declared.add(record["uses"])
        _motif(catalog, record["uses"], record["sha256"], "handler", report, path, location)
    for location, selected in _selections(execution):
        if not isinstance(selected, list) or any(not isinstance(item, str) for item in selected):
            report.add(
                "error",
                "motif.selection",
                "motifs",
                "Worker motifs must be a list of exact references",
                execution_path,
                pointer(location),
            )
            continue
        if len(set(selected)) != len(selected):
            report.add(
                "error",
                "motif.selection",
                "motifs",
                "Worker selects the same motif twice",
                execution_path,
                pointer(location),
            )
        for reference in selected:
            if reference not in declared:
                report.add(
                    "error",
                    "motif.undeclared",
                    "motifs",
                    f"Worker selects undeclared handler motif {reference}",
                    execution_path,
                    pointer(location),
                    "Pin it in dependencies.motifs with its catalog sha256",
                )
