"""Check policies: graphs of approved operations that one handler step follows.

The rules live in the ``mn-motifs.policy_step`` component. Synapsy runs that pinned file, which
has no imports, on the two JSON documents of a policy. It never runs code from a blueprint.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from functools import lru_cache
from importlib.resources import files as resources
from pathlib import Path
from typing import Any

from ..catalog import Catalog
from ..io import SynapsyError, pointer, read_json, read_text
from ..models import VerificationReport
from .dynamics import templates

MOTIF = "mn-motifs.policy_step"
FOLDER = "payloads/config/policies"
POLICY_FILE = re.compile(rf"{FOLDER}/([a-z][a-z0-9_]*)/policy\.json")
INTERFACE = "mirror-neuron:motifs/policy-step@1.0.0"
MEMORY_LIMIT = 256 * 1024 * 1024
FUEL_LIMIT = 10_000_000_000


def policy_file(name: str, part: str = "policy") -> str:
    return f"{FOLDER}/{name}/{part}.json"


@lru_cache(maxsize=2)
def _component(path: Path, digest: str | None):
    from wasmtime import Config, Engine
    from wasmtime.component import Component

    data = path.read_bytes()
    if digest and hashlib.sha256(data).hexdigest() != digest:
        raise SynapsyError(f"The policy component does not match its catalog entry: {path}")
    config = Config()
    config.consume_fuel = True
    engine = Engine(config)
    return engine, Component(engine, data)


def _selected_component(catalog: Catalog):
    """The component of the selected catalog, or the one that Synapsy ships."""
    entry = catalog.find("motif", MOTIF)
    if entry and Path(entry.source).is_file():
        return _component(Path(entry.source), entry.metadata["sha256"])
    return _component(Path(str(resources("synapsy").joinpath("data/policy_step.wasm"))), None)


def policy_report(policy: Any, operations: Any, catalog: Catalog) -> dict:
    """``valid``, ``problems`` and, for a valid policy, its ``policy_id``."""
    from wasmtime import Store, WasmtimeError
    from wasmtime.component import Linker

    engine, component = _selected_component(catalog)
    request = {"operation": "check", "policy": policy, "operations": operations}
    try:
        with Store(engine) as store, Linker(engine) as linker:
            store.set_limits(memory_size=MEMORY_LIMIT)
            store.set_fuel(FUEL_LIMIT)
            # The linker stays empty: the component can reach nothing.
            instance = linker.instantiate(store, component)
            interface = component.get_export_index(INTERFACE)
            decide = instance.get_func(store, component.get_export_index("decide", interface))
            result = decide(store, json.dumps(request, ensure_ascii=False))
            decide.post_return(store)
    except WasmtimeError as exc:
        raise SynapsyError("The policy is too large or too complex to check") from exc
    if result.tag != "ok":
        raise SynapsyError(f"The policy could not be checked: {str(result.payload)[:500]}")
    return json.loads(result.payload)


def _selects_motif(execution: dict, identifier: str, step: dict) -> bool:
    """Whether the step's worker gets the policy component. The most specific list wins."""
    workers = execution.get("workers", {})
    levels = [execution.get("defaults", {}).get("worker")]
    for group in workers.get("groups", []):
        members = group.get("steps") or group.get("step_ids") or group.get("ids") or []
        if identifier in members:
            levels.append(group)
    levels += [workers.get("by_step", {}).get(identifier), step.get("worker")]
    selected: Any = []
    for level in levels:
        values = level.get("with") if isinstance(level, dict) else None
        if isinstance(values, dict) and "motifs" in values:
            selected = values["motifs"]
    return any(str(item).partition("@")[0] == MOTIF for item in selected or [])


def step_policies(workflow: dict, execution: dict) -> dict[str, str | None]:
    """The policy that each step with the policy component names in ``run.with.policy``."""
    steps = [(step["id"], step) for step in workflow.get("steps", [])]
    steps += [(location[-1], template) for location, template in templates(workflow).items()]
    return {
        identifier: _named(step)
        for identifier, step in steps
        if _selects_motif(execution, identifier, step)
    }


def _named(step: dict) -> str | None:
    run = step.get("run")
    values = run.get("with") if isinstance(run, dict) else None
    name = values.get("policy") if isinstance(values, dict) else None
    return name if isinstance(name, str) else None


def check_policies(
    root: Path,
    workflow: dict,
    execution: dict,
    catalog: Catalog,
    report: VerificationReport,
    workflow_path: str,
) -> None:
    def add(severity, code, message, path=workflow_path, location="", fix=""):
        report.add(severity, "policy." + code, "policies", message, path, location, fix)

    found = {}
    for path in report.files:
        if path.startswith(FOLDER + "/"):
            found.setdefault(path.split("/")[3], set()).add(path)
    used = step_policies(workflow, execution)
    for identifier, name in used.items():
        if name is None:
            add(
                "warning",
                "unnamed",
                f"Step {identifier} has the policy component but names no policy to check",
                fix="Set run.with.policy to the policy's folder name, or remove the motif",
            )
        elif name not in found:
            add(
                "error",
                "missing",
                f"Step {identifier} follows the policy {name}, which is not in the package",
                fix=f"Add {policy_file(name)} and {policy_file(name, 'operations')}",
            )
    for step in workflow.get("steps", []):
        if step["id"] not in used and _named(step) in found:
            add(
                "error",
                "motif",
                f"Step {step['id']} names a policy, but its worker lacks the policy component",
                fix=f"Pin {MOTIF}@1 in dependencies.motifs and add it to the worker's with.motifs",
            )
    literals = _payload_literals(root, report.files) if found else set()
    identities = {}
    for name in sorted(found):
        source, supplied = policy_file(name), policy_file(name, "operations")
        absent = [path for path in (source, supplied) if path not in found[name]]
        for path in absent:
            add("error", "file", f"The policy {name} needs this file", path)
        if name not in used.values():
            add("warning", "unused", f"No step follows the policy {name}", source)
        if absent:
            continue
        try:
            policy, operations = read_json(root / source), read_json(root / supplied)
            result = policy_report(policy, operations, catalog)
        except SynapsyError as exc:
            add("error", "document", str(exc), source)
            continue
        nodes = policy.get("nodes")
        for problem in result["problems"]:
            place = problem["at"]
            known = isinstance(nodes, dict) and place in nodes
            add(
                "error",
                problem["problem"],
                f"{place}: {problem['detail']}" if place else problem["detail"],
                source,
                pointer(("nodes", place)) if known else "",
            )
        if result["valid"]:
            identities[name] = result["policy_id"]
            _check_timeouts(workflow, used, name, policy, add)
        for operation in sorted(set(operations) - literals):
            add(
                "warning",
                "operation_unhandled",
                f"No payload code names the operation {operation}",
                supplied,
                pointer((operation,)),
                "Give run_policy_step one callback for each operation",
            )
    if found or used:
        report.metrics["policies"] = identities
        report.checks["policies"] = "completed: structure and guarantees; rehearse the behavior"


def _check_timeouts(workflow: dict, used: dict, name: str, policy: dict, add) -> None:
    """A policy must reach its own safe ending before Core stops the step."""
    seconds = policy["limits"]["max_seconds"]
    for index, step in enumerate(workflow.get("steps", [])):
        limit = (step.get("control") or {}).get("timeout_seconds")
        if used.get(step["id"]) == name and limit is not None and limit <= seconds:
            add(
                "error",
                "timeout",
                f"Step {step['id']} stops after {limit} s, before the policy's {seconds} s",
                location=pointer(("steps", index, "control", "timeout_seconds")),
                fix="Set limits.max_seconds well below the step's timeout_seconds",
            )


def _payload_literals(root: Path, paths: list[str]) -> set[str]:
    literals = set()
    for path in paths:
        if path.startswith("payloads/") and path.endswith(".py"):
            try:
                tree = ast.parse(read_text(root / path))
            except (SynapsyError, SyntaxError):
                continue  # The source check reports it.
            literals |= {
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
    return literals


def loosened(before: dict, after: dict, operations: dict) -> list[str]:
    """What a new version allows that the old one did not, for a person to judge."""
    found = []

    def larger(place: str, old: Any, new: Any) -> None:
        if isinstance(old, int | float) and isinstance(new, int | float) and new > old:
            found.append(f"{place}: {old} to {new}")

    for name, new in after["limits"].items():
        larger(f"limits.{name}", before["limits"].get(name), new)
    for name, new in after.get("values", {}).items():
        old = before.get("values", {}).get(name)
        if old is None:
            continue
        larger(f"values.{name}.max", old.get("max"), new.get("max"))
        if isinstance(old.get("min"), int | float) and new.get("min", old["min"]) < old["min"]:
            found.append(f"values.{name}.min: {old['min']} to {new['min']}")
        for bound in ("min", "max", "choices"):
            if bound in old and bound not in new:
                found.append(f"values.{name}.{bound}: removed")
        extra = [item for item in new.get("choices") or [] if item not in old.get("choices", [])]
        if extra and "choices" in old:
            found.append(f"values.{name}.choices: added {json.dumps(extra)}")
    for name, new in after["nodes"].items():
        old = before["nodes"].get(name, {})
        operation = new.get("operation")
        if operation != old.get("operation") and operations[operation]["effect"] == "change":
            found.append(f"nodes.{name}: new call of {operation}, which changes something")
        if new["type"] == "repeat" and not old:
            found.append(f"nodes.{name}: new repeat, up to {new['max_times']} times")
        larger(f"nodes.{name}.max_times", old.get("max_times"), new.get("max_times"))
        larger(f"nodes.{name}.timeout_s", old.get("timeout_s"), new.get("timeout_s"))
        earlier = {item["id"]: item for item in old.get("options", [])}
        for option in new.get("options", []) if old else []:
            place = f"nodes.{name}.options.{option['id']}"
            if option["id"] not in earlier:
                found.append(f"{place}: new option")
                continue
            times = (item.get("max_times", 1) for item in (earlier[option["id"]], option))
            larger(f"{place}.max_times", *times)
    return found
