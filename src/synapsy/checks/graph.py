from __future__ import annotations

from collections import deque
from typing import Any

from ..models import VerificationReport
from .motifs import MotifExpansion


def check_graph(
    workflow: dict[str, Any],
    execution: dict[str, Any],
    blocks: dict[str, Any],
    report: VerificationReport,
    workflow_path: str,
    execution_path: str,
    motifs: MotifExpansion | None = None,
) -> dict[str, set[str]]:
    motifs = motifs or MotifExpansion()
    steps = workflow.get("steps", [])
    ids = [step["id"] for step in steps]
    agents = execution.get("agents", {})
    # A step may use a registered worker or an authored node.
    bindings = set(agents.get("registry", {})) | {
        node["node_id"] for key in ("nodes", "extra_nodes") for node in agents.get(key, [])
    }
    report.metrics["logical_steps"] = len(ids)
    if len(set(ids)) != len(ids):
        report.add(
            "error",
            "graph.duplicate_step",
            "topology",
            "Step IDs must be unique",
            workflow_path,
            "/steps",
            "Give each step a distinct ID",
        )
    if "edges" in workflow and any("needs" in step for step in steps):
        report.add(
            "error",
            "graph.mixed_edges",
            "topology",
            "Use needs or edges, not both",
            workflow_path,
            fix="Choose one logical dependency representation",
        )
    parents: dict[str, set[str]] = {identifier: set() for identifier in ids}
    edges = [(parent, step["id"]) for step in steps for parent in step.get("needs", [])]
    edges.extend((edge["from"], edge["to"]) for edge in workflow.get("edges", []))
    # Motif bindings add dependencies at compilation; unknown steps are reported there.
    edges.extend(edge for edge in motifs.edges if edge[0] in parents and edge[1] in parents)
    for source, target in edges:
        if source not in parents or target not in parents:
            report.add(
                "error",
                "graph.unknown_step",
                "topology",
                f"Dependency {source} → {target} references an unknown step",
                workflow_path,
                fix="Declare the step or correct the dependency",
            )
        else:
            parents[target].add(source)
    children: dict[str, list[str]] = {identifier: [] for identifier in parents}
    for child, upstream in parents.items():
        for parent in upstream:
            children[parent].append(child)
    pending = {key: len(value) for key, value in parents.items()}
    ready = deque(key for key, value in pending.items() if not value)
    report.metrics["entry_steps"] = sorted(ready)
    report.metrics["terminal_steps"] = sorted(key for key, value in children.items() if not value)
    visited = 0
    ancestors = {key: set() for key in parents}
    while ready:
        parent = ready.popleft()
        visited += 1
        for child in children[parent]:
            ancestors[child].update(ancestors[parent] | {parent})
            pending[child] -= 1
            if pending[child] == 0:
                ready.append(child)
    if visited != len(parents):
        report.add(
            "error",
            "graph.cycle",
            "topology",
            "Logical workflow contains a cycle",
            workflow_path,
            fix="Use a dynamic region or a bounded child workflow for loops",
        )
    if execution.get("mode") == "compiled":
        for index, step in enumerate(steps):
            if step["id"] in motifs.steps:
                continue  # The bound workflow motif supplies the implementation.
            implementation = any(
                step.get(key) for key in ("run", "agent_id", "implementation", "control")
            )
            if step["id"] not in blocks.get("steps", {}) and not implementation:
                report.add(
                    "error",
                    "graph.no_implementation",
                    "topology",
                    "Compiled step has no block, StepSpec or agent implementation",
                    workflow_path,
                    f"/steps/{index}",
                    "Select a catalog block or declare an executable implementation",
                )
            if step["id"] not in blocks.get("steps", {}):
                run = step.get("run")
                if not isinstance(run, dict) or not any(
                    run.get(key) for key in ("definition", "handler", "agent", "wit")
                ):
                    report.add(
                        "error",
                        "graph.run_target",
                        "topology",
                        "Compiled steps require a run object with definition, handler, agent, or wit",
                        workflow_path,
                        f"/steps/{index}/run",
                    )
                elif run.get("definition") and (run.get("handler") or run.get("agent")):
                    report.add(
                        "error",
                        "graph.run_conflict",
                        "topology",
                        "StepSpec definition cannot be combined with a handler or agent",
                        workflow_path,
                        f"/steps/{index}/run",
                    )
                elif run.get("agent") and not run.get("handler") and run["agent"] not in bindings:
                    report.add(
                        "error",
                        "graph.agent_binding",
                        "topology",
                        "Step references an unknown agent registry binding",
                        workflow_path,
                        f"/steps/{index}/run/agent",
                    )
    graph = execution.get("agents", {})
    if not isinstance(graph, dict):
        return ancestors
    nodes = (
        graph.get("nodes", [])
        if execution.get("mode") == "explicit"
        else graph.get("extra_nodes", [])
    )
    physical_ids = [node["node_id"] for node in nodes]
    report.metrics["physical_nodes"] = len(physical_ids)
    if len(set(physical_ids)) != len(physical_ids):
        report.add(
            "error",
            "graph.duplicate_node",
            "topology",
            "Physical node IDs must be unique",
            execution_path,
            "/agents",
        )
    if execution.get("mode") == "explicit":
        if not nodes:
            report.add(
                "error",
                "graph.empty_physical",
                "topology",
                "Explicit execution requires physical nodes",
                execution_path,
                "/agents/nodes",
            )
        for index, edge in enumerate(graph.get("edges", [])):
            for key in ("from_node", "to_node"):
                if edge[key] not in physical_ids:
                    report.add(
                        "error",
                        "graph.unknown_node",
                        "topology",
                        "Edge references an unknown physical node",
                        execution_path,
                        f"/agents/edges/{index}/{key}",
                    )
        for key in ("entrypoints", "auxiliary_entrypoints"):
            for identifier in graph.get(key, []):
                if identifier not in physical_ids:
                    report.add(
                        "error",
                        "graph.unknown_entrypoint",
                        "topology",
                        "Entrypoint references an unknown physical node",
                        execution_path,
                        f"/agents/{key}",
                    )
    return ancestors
