"""Validate execution bindings against the selected SDK and agent definitions."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, NamedTuple

from ..catalog import Catalog
from ..io import package_path, pointer, read_text
from ..models import VerificationReport
from ..schemas import SchemaBundle
from .access import check_access, runner_name
from .dynamics import templates

# Retired runner names that are ordinary words outside a runner choice.
RUNNER_WORDS = frozenset({"host_local", "openshell"})


class Workers(NamedTuple):
    """What the source checks need to know about the workers that run its handlers."""

    uploaded: set[str]
    custom_command: bool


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


def renamed(value: Any, names: dict[str, str], field: str = "", path: tuple = ()):
    """Yield (location, retired name, replacement), as the SDK reports them."""

    def replacement(name: str) -> str | None:
        stem, separator, version = name.partition("@")
        if stem in RUNNER_WORDS and field not in {"runner", "python_placements"}:
            return None
        new = names.get(stem)
        return new and new + separator + version

    if isinstance(value, str):
        if new := replacement(value):
            yield path, value, new
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from renamed(item, names, field, (*path, index))
    elif isinstance(value, dict):
        for key, item in value.items():
            if field == "python_placements" and (new := replacement(key)):
                yield (*path, key), key, new
            else:
                yield from renamed(item, names, key, (*path, key))


def _place(group: dict, config: dict, fail) -> dict:
    """Apply the stock Python placement that ``skill_runtime.driver`` selects."""
    if "python_placements" not in group:
        return group
    group = dict(group)
    choices, shared = group.pop("python_placements"), group.get("with", {})
    if (
        not isinstance(choices, dict)
        or set(choices) != {"docker_worker", "native"}
        or not isinstance(shared, dict)
        or any(not isinstance(options, dict) for options in choices.values())
        or "uses" in group
    ):
        fail("Declare docker_worker and native placements, and no uses, in the worker group")
        return group
    selectors = {"runner", "runner_module"}
    if any((set(shared) | selectors) & set(o) for o in choices.values()) or selectors & set(shared):
        fail("Keep shared options and each placement's options separate, without a runner")
        return group
    runtime = config.get("skill_runtime", {})
    driver = runtime.get("driver", "docker_worker") if isinstance(runtime, dict) else None
    if driver not in choices:
        fail("skill_runtime.driver must be docker_worker or native")
        return group
    template = "worker_python_native" if driver == "native" else "worker_python_docker"
    return {**group, "uses": f"mn-motifs.{template}@1", "with": {**shared, **choices[driver]}}


def _dockerfile(effective: dict) -> str | None:
    """The package path of the Dockerfile that preparation builds for a Docker worker."""
    keys = ("build_context", "docker_worker_image", "build")
    context = next((effective[key] for key in keys if effective.get(key)), "")
    if not isinstance(context, str) or not context or "://" in context:
        return None
    context = context.removesuffix("Dockerfile").strip("/").removeprefix(".").strip("/")
    dockerfile = str(effective.get("dockerfile") or "Dockerfile").removeprefix("./")
    if context and not dockerfile.startswith(context + "/"):
        dockerfile = f"{context}/{dockerfile}"
    return f"payloads/{dockerfile}"


def _check_image(
    identifier: str, effective: dict, root: Path, report: VerificationReport, path: str
) -> set[str]:
    """Check the image a Docker worker builds; return the payload folders it copies in."""
    dockerfile = _dockerfile(effective)
    if dockerfile is None:
        return set()
    if dockerfile not in report.files:
        report.add(
            "error",
            "execution.docker_build",
            "execution",
            f"Worker {identifier} builds its image from {dockerfile}, which does not exist",
            path,
            fix="Add that Dockerfile, for example with FROM python:3.12-slim-bookworm and WORKDIR /mn/job/runtime; preparation adds the declared packages",
        )
        return set()
    lines = [line.split() for line in read_text(package_path(root, dockerfile)).splitlines()]
    bases = {
        word
        for words in lines
        if words and words[0].upper() == "FROM"
        for word in words[1:]
        if not word.startswith("--")
    }
    if effective.get("image") in bases:
        report.add(
            "warning",
            "execution.docker_image",
            "execution",
            f"Worker {identifier} would replace its base image {effective['image']} with the one it builds",
            path,
            fix="Name the built image in image, for example localhost/mirror-neuron/<blueprint>:<version>",
        )
    return {
        word.removeprefix("./").split("/")[0]
        for words in lines
        if words and words[0].upper() in {"COPY", "ADD"}
        for word in words[1:-1]
        if not word.startswith("--")
    }


def _uploads(effective: dict) -> set[str]:
    """The payload folders this worker's own configuration uploads."""
    entries = effective.get("upload_paths")
    sources = [e.get("source") for e in entries or [] if isinstance(e, dict)]
    sources.append(effective.get("upload_path"))
    return {s.removeprefix("./").split("/")[0] or "." for s in sources if isinstance(s, str)}


def _carries_npm(effective: dict, execution: dict, runners: dict, files: list[str]) -> bool:
    """Whether preparation can give this worker the pinned npm packages."""
    runner = runner_name(effective, runners)
    if runner == "wasmtime":
        return bool(
            {"agent-skills.run", "packages.call"} & set(effective.get("wasm_capabilities") or [])
        )
    if runner == "native":
        return bool(
            effective.get("python_environment")
            and execution.get("requirements", {}).get("os")
            and execution.get("runtime", {}).get("placement", {}).get("must_run_local") is True
        )
    return runner == "docker_worker" and _dockerfile(effective) in files


def check_execution(
    root: Path,
    workflow: dict,
    execution: dict,
    config: dict,
    dependencies: dict,
    catalog: Catalog,
    schemas: SchemaBundle,
    report: VerificationReport,
    path: str,
) -> Workers | None:
    """Check the workers and describe how they run handlers, when known."""
    retired = list(renamed(execution, schemas.authoring["renamed"]))
    for location, old, new in retired:
        report.add(
            "error",
            "execution.renamed",
            "execution",
            f"{old} was renamed; use {new}",
            path,
            pointer(location),
            "Review the worker's isolation when changing its runner",
        )
    if retired:
        report.checks["execution"] = "blocked by renamed runners or templates"
        return None
    compilation = schemas.schemas[schemas.identifier("execution")].get(
        "x-mn-compilation-defaults", {}
    )
    defaults = compilation.get("worker_defaults", {})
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
        return None
    workers = execution.get("workers", {})
    groups, by_step = workers.get("groups", []), workers.get("by_step", {})
    if (
        not isinstance(groups, list)
        or any(not isinstance(group, dict) for group in groups)
        or not isinstance(by_step, dict)
    ):
        report.add(
            "error",
            "execution.workers_shape",
            "execution",
            "Worker groups must be an array of objects and by_step an object",
            path,
            "/workers",
        )
        return None

    def placed(index: int, group: dict) -> dict:
        def fail(message: str) -> None:
            report.add(
                "error",
                "execution.placement",
                "execution",
                message,
                path,
                f"/workers/groups/{index}/python_placements",
            )

        return _place(group, config, fail)

    groups = [placed(index, group) for index, group in enumerate(groups)]
    instances, npm_ready, uploaded, custom_command = [], False, set(), False
    if execution.get("mode") == "compiled":
        uploaded = {item["source"].split("/")[0] for item in compilation.get("upload_paths", [])}
        # Templates get their worker before the run starts, exactly like fixed steps.
        steps = [(step["id"], step) for step in workflow.get("steps", [])]
        steps += [(location[-1], template) for location, template in templates(workflow).items()]
        runtime_config = config.get("skill_runtime", {})
        runtime_defaults = {
            "with": {
                key: runtime_config[key]
                for key in ("image", "docker_worker_image", "network")
                if isinstance(runtime_config, dict) and runtime_config.get(key)
            }
        }
        for identifier, step in steps:
            worker = merge(merge(defaults, runtime_defaults), declared)
            for group in groups:
                # Same selector form as the source compiler.
                selector = group.get("steps") or group.get("step_ids") or group.get("ids")
                if isinstance(selector, list) and identifier in {str(item) for item in selector}:
                    worker = merge(worker, group)
            for value in (by_step.get(identifier, {}), step.get("worker", {})):
                if isinstance(value, dict):
                    worker = merge(worker, value)
            if worker.get("enabled") is not False:
                instances.append((identifier, worker, True))
    for collection in ("nodes", "extra_nodes"):
        for node in execution.get("agents", {}).get(collection, []):
            if "uses" in node:
                instances.append((node["node_id"], node, False))
            elif isinstance(node.get("config"), dict):
                check_access(
                    node["node_id"], node["config"], dependencies, execution, schemas, report, path
                )
                uploaded |= _uploads(node["config"])
                if runner_name(node["config"], schemas.authoring["runners"]) == "docker_worker":
                    uploaded |= _check_image(node["node_id"], node["config"], root, report, path)
                npm_ready = npm_ready or _carries_npm(
                    node["config"], execution, schemas.authoring["runners"], report.files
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
        check_access(identifier, effective, dependencies, execution, schemas, report, path)
        custom_command = custom_command or bool({"command", "script"} & set(values))
        uploaded |= _uploads(effective)
        if runner_name(effective, schemas.authoring["runners"]) == "docker_worker":
            uploaded |= _check_image(identifier, effective, root, report, path)
        npm_ready = npm_ready or _carries_npm(
            effective, execution, schemas.authoring["runners"], report.files
        )
    npm = [item["name"] for item in dependencies.get("skills", []) if item.get("type") == "npm"]
    if npm and not npm_ready:
        report.add(
            "error",
            "execution.npm_worker",
            "execution",
            f"No worker can carry the npm packages {', '.join(sorted(npm))}",
            path,
            fix="Give a Docker worker its own payloads/<folder>/Dockerfile and name that folder in docker_worker_image",
        )
    report.checks["execution"] = (
        "completed against frozen SDK defaults and selected agent templates"
    )
    return Workers(uploaded, custom_command)
