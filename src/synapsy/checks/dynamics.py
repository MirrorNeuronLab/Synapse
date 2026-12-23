"""Check adaptive regions and auto-fix against the SDK's bounded workflow rules."""

from __future__ import annotations

from typing import Any

from ..io import pointer
from ..models import VerificationReport

LIMITS = {"max_patches": 100_000, "max_active_steps": 1_000, "max_operations_per_patch": 256}
ADVISOR = "mn_auto_fix_advisor"


def dynamic_enabled(workflow: dict[str, Any]) -> bool:
    dynamic = workflow.get("dynamic")
    return isinstance(dynamic, dict) and dynamic.get("enabled") is True


def auto_fix_enabled(workflow: dict[str, Any]) -> bool:
    return workflow.get("auto_fix", {}).get("enabled") is True


def templates(workflow: dict[str, Any]) -> dict[tuple, dict[str, Any]]:
    """Steps a run may start later, by location; each needs an admitted worker up front."""
    groups = []
    if dynamic_enabled(workflow):
        groups.append((("dynamic", "templates"), workflow["dynamic"].get("templates")))
    for parent, child in workflow.get("child_workflows", {}).items():
        groups.append((("child_workflows", parent, "templates"), child.get("templates")))
    if auto_fix_enabled(workflow):
        groups.append((("auto_fix", "templates"), workflow["auto_fix"].get("templates")))
    return {
        (*location, identifier): template
        for location, group in groups
        if isinstance(group, dict)
        for identifier, template in group.items()
        if isinstance(template, dict)
    }


def check_dynamics(
    workflow: dict[str, Any], execution: dict[str, Any], report: VerificationReport, path: str
) -> None:
    def fail(code: str, message: str, *location, fix: str = "") -> None:
        report.add("error", code, "dynamics", message, path, pointer(location), fix)

    steps = {step["id"]: step for step in workflow.get("steps", [])}
    mode = workflow.get("mode", "static_dag")
    enabled = dynamic_enabled(workflow)
    report.metrics["dynamic"] = enabled
    report.metrics["auto_fix"] = auto_fix_enabled(workflow)
    if mode not in {"static_dag", "dynamic_dag"}:
        fail("dynamic.mode", "Workflow mode must be static_dag or dynamic_dag", "mode")
    elif enabled != (mode == "dynamic_dag"):
        fail(
            "dynamic.mode",
            "workflow.mode dynamic_dag and dynamic.enabled true must be set together",
            "mode",
            fix="Set both to allow run-time changes, or neither to keep the graph fixed",
        )
    if enabled:
        _check_dynamic(workflow, execution, steps, fail, report, path)
    if auto_fix_enabled(workflow):
        _check_auto_fix(workflow["auto_fix"], steps, fail)
    if execution.get("mode") == "compiled":
        for location, template in templates(workflow).items():
            # A child template may instead bind a block, or name its planner step.
            if location[0] != "child_workflows":
                _check_template(location, template, fail)


def _check_template(location: tuple, template: dict[str, Any], fail) -> None:
    run = template.get("run")
    implementations = (
        [key for key in ("handler", "agent", "wit") if run.get(key)]
        if isinstance(run, dict)
        else []
    )
    if len(implementations) != 1 or "definition" in run:
        fail(
            "dynamic.template",
            "A compiled template needs a run object with exactly one handler, agent or wit",
            *location,
            "run",
        )


def _check_dynamic(workflow, execution, steps, fail, report, path) -> None:
    dynamic = workflow["dynamic"]
    if dynamic.get("apply_at") != "between_steps":
        fail("dynamic.apply_at", "dynamic.apply_at must be between_steps", "dynamic", "apply_at")
    admitted = dynamic.get("templates")
    if not isinstance(admitted, dict) or not admitted:
        fail("dynamic.templates", "Declare at least one template", "dynamic", "templates")
        admitted = {}
    for identifier in set(admitted) & set(steps):
        fail(
            "dynamic.template_id",
            f"Template {identifier} has the same ID as a fixed step",
            "dynamic",
            "templates",
            identifier,
        )
    limits = dynamic.get("limits", {})
    if not isinstance(limits, dict):
        fail("dynamic.limits", "dynamic.limits must be an object", "dynamic", "limits")
        limits = {}
    for key, cap in {**LIMITS, "max_instance_input_bytes": None}.items():
        value = limits.get(key, 1)
        if type(value) is not int or value < 1 or (cap and value > cap):
            bound = f" no greater than {cap}" if cap else ""
            fail("dynamic.limits", f"{key} must be a positive integer{bound}", "dynamic", "limits")
    edges = {edge["id"]: edge for edge in workflow.get("edges", []) if edge.get("id")}
    regions = dynamic.get("regions")
    if not isinstance(regions, list) or not regions:
        fail("dynamic.regions", "Declare at least one region", "dynamic", "regions")
        return
    seen, owned = set(), set()
    for index, region in enumerate(regions):
        where = ("dynamic", "regions", index)
        if not isinstance(region, dict):
            fail("dynamic.regions", "A region must be an object", *where)
            continue
        identifier, controller = region.get("id"), region.get("controller")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in seen:
            fail("dynamic.region_id", "Each region needs its own ID", *where, "id")
        seen.add(str(identifier))
        if controller not in steps:
            fail(
                "dynamic.controller",
                "The region controller must be a fixed step",
                *where,
                "controller",
            )
        else:
            retry = steps[controller].get("control", {}).get("retry", {})
            attempts = retry.get("max_attempts", 2) if isinstance(retry, dict) else 2
            if isinstance(attempts, int) and attempts < 2:
                report.add(
                    "warning",
                    "dynamic.controller_retry",
                    "dynamics",
                    f"Controller {controller} has one attempt, so it cannot correct a refused patch",
                    path,
                    pointer((*where, "controller")),
                    "Give the controller at least two attempts",
                )
        allowed = region.get("templates")
        if (
            not isinstance(allowed, list)
            or not allowed
            or any(not isinstance(item, str) or item not in admitted for item in allowed)
        ):
            fail(
                "dynamic.region_templates",
                "Region templates must name declared templates",
                *where,
                "templates",
            )
        strategy, mutable = region.get("strategy"), region.get("mutable_edges") or []
        if strategy == "checkpoint_fanout":
            if mutable:
                fail(
                    "dynamic.mutable_edges",
                    "checkpoint_fanout takes no mutable_edges",
                    *where,
                    "mutable_edges",
                )
            continue
        if strategy != "replace_path":
            fail(
                "dynamic.strategy",
                "Region strategy must be replace_path or checkpoint_fanout",
                *where,
                "strategy",
            )
            continue
        if region.get("exit") not in steps:
            fail("dynamic.exit", "The region exit must be a fixed step", *where, "exit")
        if not isinstance(mutable, list) or not mutable:
            fail(
                "dynamic.mutable_edges",
                "replace_path must name the edges it may change",
                *where,
                "mutable_edges",
                fix="Declare workflow.edges with IDs and list the controller-to-exit edge",
            )
            continue
        for edge_id in mutable:
            edge = edges.get(edge_id) if isinstance(edge_id, str) else None
            if (
                edge is None
                or (edge["from"], edge["to"]) != (controller, region.get("exit"))
                or edge_id in owned
            ):
                fail(
                    "dynamic.mutable_edges",
                    f"Edge {edge_id} must join this region's controller to its exit, and belong to no other region",
                    *where,
                    "mutable_edges",
                )
            owned.add(str(edge_id))


def _check_auto_fix(auto_fix: dict[str, Any], steps: dict, fail) -> None:
    declared = auto_fix.get("templates", {})
    if ADVISOR in declared:
        fail("auto_fix.reserved", f"{ADVISOR} is reserved for the advisor", "auto_fix", "templates")
    for step, choices in auto_fix.get("substitutes", {}).items():
        where = ("auto_fix", "substitutes", step)
        if step not in steps:
            fail("auto_fix.step", f"Unknown step: {step}", *where)
        for choice in set(choices) - set(declared):
            fail("auto_fix.substitute", f"Undeclared template: {choice}", *where)
    for step in set(auto_fix.get("steps", [])) - set(steps):
        fail("auto_fix.step", f"Unknown step: {step}", "auto_fix", "steps")
    actions = auto_fix.get("actions")
    for action in auto_fix.get("fallback", []):
        if action not in actions if actions is not None else action == "skip":
            fail(
                "auto_fix.fallback",
                f"Fallback {action} must also be in auto_fix.actions",
                "auto_fix",
                "fallback",
            )
