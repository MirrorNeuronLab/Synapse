"""Validate execution bindings against the selected SDK and agent definitions."""

from __future__ import annotations

import copy

from ..catalog import Catalog
from ..models import VerificationReport
from ..schemas import SchemaBundle


def merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key == "stereotype" and key in result and isinstance(value, str):
            previous = result[key] if isinstance(result[key], list) else [result[key]]
            result[key] = list(dict.fromkeys([*previous, value]))
        elif isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def check_execution(
    workflow: dict,
    execution: dict,
    config: dict,
    catalog: Catalog,
    schemas: SchemaBundle,
    report: VerificationReport,
    path: str,
) -> None:
    defaults = (
        schemas.schemas[schemas.identifier("execution")]
        .get("x-mn-compilation-defaults", {})
        .get("worker_defaults", {})
    )
    declared = execution.get("defaults", {}).get("worker", {})
    if not isinstance(declared, dict):
        report.add(
            "error",
            "execution.worker_shape",
            "execution",
            "defaults.worker must be an object",
            path,
            "/defaults/worker",
        )
        return
    workers = execution.get("workers", {})
    groups, by_step = workers.get("groups", []), workers.get("by_step", {})
    if not isinstance(groups, list) or not isinstance(by_step, dict):
        report.add(
            "error",
            "execution.workers_shape",
            "execution",
            "Worker groups must be an array and by_step an object",
            path,
            "/workers",
        )
        return
    instances = []
    if execution.get("mode") == "compiled":
        for step in workflow.get("steps", []):
            runtime_config = config.get("skill_runtime", {})
            runtime_defaults = {
                "with": {
                    key: runtime_config[key]
                    for key in ("image", "docker_worker_image", "network")
                    if isinstance(runtime_config, dict) and runtime_config.get(key)
                }
            }
            worker = merge(merge(defaults, runtime_defaults), declared)
            for group in groups:
                if not isinstance(group, dict):
                    report.add(
                        "error",
                        "execution.group_shape",
                        "execution",
                        "Worker groups must contain objects",
                        path,
                        "/workers/groups",
                    )
                    continue
                # Same selector form as the source compiler.
                selector = group.get("steps") or group.get("step_ids") or group.get("ids")
                if isinstance(selector, list) and step["id"] in {str(item) for item in selector}:
                    worker = merge(worker, group)
            for value in (by_step.get(step["id"], {}), step.get("worker", {})):
                if isinstance(value, dict):
                    worker = merge(worker, value)
            if worker.get("enabled") is not False:
                instances.append((step["id"], worker, True))
    for collection in ("nodes", "extra_nodes"):
        instances.extend(
            (node["node_id"], node, False)
            for node in execution.get("agents", {}).get(collection, [])
            if "uses" in node
        )
    for identifier, worker, compiled in instances:
        entry = catalog.find("agent", str(worker.get("uses", "")).partition("@")[0])
        if entry is None:
            report.add(
                "error",
                "execution.agent",
                "execution",
                f"Worker {identifier} selects an unknown agent",
                path,
                fix="Use an agent from the selected catalog",
            )
            continue
        values = worker.get("with", {})
        if not isinstance(values, dict):
            report.add(
                "error",
                "execution.with",
                "execution",
                f"Worker {identifier} requires an object for with",
                path,
            )
            continue
        stereotypes = values.get("stereotype", [])
        stereotypes = [stereotypes] if isinstance(stereotypes, str) else stereotypes
        if not isinstance(stereotypes, list) or any(
            not isinstance(value, str) for value in stereotypes
        ):
            report.add(
                "error",
                "execution.stereotype_shape",
                "execution",
                "Stereotype must be a string or array of strings",
                path,
            )
            continue
        effective = dict(entry.metadata.get("defaults", {}))
        for stereotype in stereotypes:
            definition = entry.metadata.get("stereotypes", {}).get(stereotype)
            if not isinstance(definition, dict):
                report.add(
                    "error",
                    "execution.stereotype",
                    "execution",
                    f"Worker {identifier}: stereotype {stereotype} is not defined by {entry.id}",
                    path,
                    fix="Replace inherited stereotypes with an explicit list for the selected template",
                )
            else:
                effective = merge(effective, definition.get("with", {}))
        effective = merge(effective, values)
        for required in entry.metadata.get("inputs", {}).get("required", []):
            if compiled and required in {"upload_path", "script", "command"}:
                continue  # The compiler owns stock worker bindings.
            if not effective.get(required):
                report.add(
                    "error",
                    "execution.required_input",
                    "execution",
                    f"Worker {identifier} is missing required agent input: {required}",
                    path,
                    fix="Set the input in execution.defaults.worker.with or a step worker",
                )
        runner = effective.get("runner")
        if runner is not None and runner not in schemas.authoring["runners"]:
            report.add(
                "error",
                "execution.runner",
                "execution",
                f"Worker {identifier} selects an unregistered runner",
                path,
            )
        if "runner" in values and "runner_module" in values:
            report.add(
                "error",
                "execution.conflicting_runner",
                "execution",
                "Select runner without also declaring runner_module",
                path,
            )
    report.checks["execution"] = (
        "completed against frozen SDK defaults and selected agent templates"
    )
