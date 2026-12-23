from __future__ import annotations

import copy
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012

from ..catalog import SDK_PACKAGE, Catalog
from ..io import SynapsyError, pointer, relative_path, walk_json
from ..models import VerificationReport
from ..schemas import schema_message
from ..wiring import (
    BLOCKS_COMPONENT,
    component_label,
    declared_components,
    requirements_for,
)


def output_records(contracts: dict) -> dict[str, dict]:
    output = contracts.get("outputs", {})
    if not isinstance(output, dict):
        raise SynapsyError("contracts.outputs must be an object")
    records = {}
    artifacts = output.get("artifacts", [])
    if not isinstance(artifacts, list):
        raise SynapsyError("contracts.outputs.artifacts must be an array")
    for item in artifacts:
        if not isinstance(item, dict) or not isinstance(item.get("artifact_id"), str):
            raise SynapsyError("Output artifacts require an artifact_id")
        key = item["artifact_id"]
        if key in records:
            raise SynapsyError("Duplicate output artifact ID")
        records[key] = dict(item)
    primary = output.get("primary")
    if primary is not None:
        if not isinstance(primary, dict) or not isinstance(
            primary.get("id") or primary.get("artifact_id"), str
        ):
            raise SynapsyError("Primary output requires an id")
        key = primary.get("id") or primary["artifact_id"]
        if key in records and records[key].get("path") != primary.get("path"):
            raise SynapsyError("Primary output path disagrees with its artifact record")
        records[key] = {**records.get(key, {}), **primary}
    return records


def publication_config(config: dict, contracts: dict) -> dict:
    """Project authored artifact_ids through the canonical contracts document."""
    ids = config.get("artifact_ids")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 64
        or any(not isinstance(item, str) for item in ids)
        or len(set(ids)) != len(ids)
    ):
        raise SynapsyError(
            "Report blocks require 1–64 distinct artifact_ids from contracts.outputs"
        )
    if "artifacts" in config:
        raise SynapsyError(
            "Authored report blocks choose artifact_ids; paths and schemas belong in contracts.outputs"
        )
    records = output_records(contracts)
    artifacts = []
    for key in ids:
        if key not in records:
            raise SynapsyError(f"Report references undeclared output artifact: {key}")
        item = records[key]
        path = relative_path(item.get("path"))
        mime = item.get("mime_type", "")
        if path == "web_ui.json":
            kind = "web_ui"
        elif path.endswith(".md") or mime == "text/markdown":
            kind = "markdown"
        elif path.endswith((".html", ".htm")) or mime == "text/html":
            kind = "html"
        elif path.endswith(".json") or mime == "application/json" or mime.endswith("+json"):
            kind = "json"
        else:
            raise SynapsyError(
                "Stock report publication supports JSON, Markdown, HTML, and Web UI outputs"
            )
        artifact = {
            "id": key,
            "path": path,
            "format": kind,
            "required": item.get("required", not item.get("optional", False)),
        }
        if kind == "json":
            if "schema" in item:
                artifact["schema"] = item["schema"]
            elif "required_fields" in item:
                artifact["schema"] = {"type": "object", "required": item["required_fields"]}
        artifacts.append(artifact)
    for artifact in artifacts:
        if artifact["format"] == "web_ui":
            refs = records[artifact["id"]].get("source_refs", [])
            candidates = [
                item
                for item in artifacts
                if item["format"] == "html"
                and (not refs or item["id"] in refs or item["path"] in refs)
            ]
            if len(candidates) != 1:
                raise SynapsyError("Web UI output must reference exactly one selected HTML output")
            artifact["target"] = candidates[0]["id"]
    return {
        **{key: value for key, value in config.items() if key != "artifact_ids"},
        "artifacts": artifacts,
    }


def check_outputs(contracts: dict, report: VerificationReport, path: str) -> None:
    inputs = contracts.get("inputs", {})
    if isinstance(inputs, dict) and "schema" in inputs:
        check_embedded_schema(inputs["schema"], report, path, "/inputs/schema")
    try:
        records = output_records(contracts)
    except SynapsyError as exc:
        report.add("error", "output.contract", "contracts", str(exc), path, "/outputs")
        return
    primary = contracts.get("outputs", {}).get("primary") or {}
    primary = primary.get("id") or primary.get("artifact_id")
    paths = set()
    for key, item in records.items():
        location = "/outputs/" + key
        try:
            relative = relative_path(item.get("path"))
            # The primary output may name a file that an artifact record also describes.
            if key != primary and relative in paths:
                report.add(
                    "warning",
                    "output.duplicate_path",
                    "contracts",
                    "Two outputs name the same file",
                    path,
                    location,
                )
            if key != primary:
                paths.add(relative)
        except SynapsyError as exc:
            report.add("error", "output.path", "contracts", str(exc), path, location)
        for flag in ("required", "optional"):
            if flag in item and type(item[flag]) is not bool:
                report.add(
                    "error",
                    "output.optionality",
                    "contracts",
                    "Output required/optional flags must be booleans",
                    path,
                    location,
                )
        if "required" in item and "optional" in item and item["required"] == item["optional"]:
            report.add(
                "error",
                "output.optionality",
                "contracts",
                "Output required and optional policies disagree",
                path,
                location,
            )
        if "schema" in item:
            check_embedded_schema(item["schema"], report, path, location + "/schema")
    if not records:
        report.add(
            "warning",
            "output.missing",
            "contracts",
            "No output artifacts are declared",
            path,
            "/outputs",
            "Declare the primary result and required artifacts",
        )
    report.metrics["output_artifacts"] = len(records)


def check_embedded_schema(
    schema: Any, report: VerificationReport, path: str, location: str
) -> None:
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, TypeError):
        report.add(
            "error",
            "contract.invalid_schema",
            "contracts",
            "Invalid embedded JSON Schema",
            path,
            location,
        )
        return

    # Resolve only document-local schemas. Do not follow remote references.
    resource = Resource.from_contents(schema, default_specification=DRAFT202012)
    resolver = (
        Registry().with_resource("urn:synapsy:embedded", resource).resolver("urn:synapsy:embedded")
    )

    def visit(value):
        if not isinstance(value, dict):
            return
        for key in ("$ref", "$dynamicRef"):
            if key in value and (not isinstance(value[key], str) or not value[key].startswith("#")):
                report.add(
                    "error",
                    "contract.remote_schema",
                    "contracts",
                    "Embedded schemas must use document-local references",
                    path,
                    location,
                )
            elif key in value:
                try:
                    resolver.lookup(value[key])
                except Unresolvable:
                    report.add(
                        "error",
                        "contract.schema_reference",
                        "contracts",
                        "Embedded schema reference cannot be resolved",
                        path,
                        location,
                    )
        if "$id" in value:
            report.add(
                "error",
                "contract.schema_id",
                "contracts",
                "Embedded block schemas cannot declare resource identifiers",
                path,
                location,
            )
        for key in ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas"):
            for child in value.get(key, {}).values():
                visit(child)
        for key in (
            "items",
            "contains",
            "additionalProperties",
            "unevaluatedProperties",
            "not",
            "if",
            "then",
            "else",
            "propertyNames",
        ):
            visit(value.get(key))
        for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            for child in value.get(key, []):
                visit(child)

    visit(schema)


def check_blocks(
    blocks: dict,
    workflow: dict,
    execution: dict,
    contracts: dict,
    dependencies: dict,
    catalog: Catalog,
    ancestors: dict[str, set[str]],
    report: VerificationReport,
    path: str,
) -> None:
    packages = dependencies.get("packages", [])
    components = declared_components(packages, catalog)
    skills = {item["name"] for item in dependencies.get("skills", [])}
    step_ids = {step["id"]: step for step in workflow.get("steps", [])}
    graph = execution.get("agents", {})
    node_ids = {
        item["node_id"] for field in ("nodes", "extra_nodes") for item in graph.get(field, [])
    }
    if not any(blocks.get(key) for key in ("steps", "services", "operations", "events")):
        report.add(
            "error", "block.empty", "blocks", "mn.blocks must declare at least one instance", path
        )
    # The compiler enables the block component itself when mn-sdk is declared.
    if BLOCKS_COMPONENT not in components and not any(
        item["name"] == SDK_PACKAGE for item in packages
    ):
        report.add(
            "error",
            "block.component",
            "dependencies",
            f"mn.blocks requires {component_label(BLOCKS_COMPONENT)} in dependencies.packages",
            path,
        )
    count = 0
    for collection in ("steps", "services", "operations", "events"):
        for identifier, instance in blocks.get(collection, {}).items():
            count += 1
            location = f"/{collection}/{identifier}"
            if collection == "steps":
                if identifier not in step_ids:
                    report.add(
                        "error",
                        "block.unknown_step",
                        "blocks",
                        "Block references an unknown logical step",
                        path,
                        location,
                    )
                elif any(
                    step_ids[identifier].get(key) for key in ("run", "agent_id", "implementation")
                ):
                    report.add(
                        "error",
                        "block.conflicting_implementation",
                        "blocks",
                        "Block steps cannot also declare run, agent_id or implementation",
                        path,
                        location,
                    )
            elif collection in {"services", "events"} and identifier not in node_ids:
                report.add(
                    "error",
                    "block.unknown_node",
                    "blocks",
                    "Block requires an existing physical executor or service node",
                    path,
                    location,
                )
            entry = catalog.find("block", instance["uses"])
            if not entry:
                report.add(
                    "error",
                    "block.unknown",
                    "blocks",
                    f"Unknown block or unsupported API version: {instance['uses']}",
                    path,
                    location + "/uses",
                    "Refresh the configured SDK/block catalog",
                )
                continue
            definition = entry.metadata
            config = copy.deepcopy(instance.get("config", {}))
            family = instance["uses"].rsplit(".", 1)[-1].split("@")[0]
            adapters = instance.get("adapters", {})
            hooks = instance.get("hooks", {})
            if collection != "steps" and any(key in instance for key in ("inputs", "outputs")):
                report.add(
                    "error",
                    "block.dag_mapping",
                    "blocks",
                    "Only DAG steps accept input/output mappings",
                    path,
                    location,
                )
            if family == "event_processing" and collection != "events":
                report.add(
                    "error",
                    "block.binding",
                    "blocks",
                    "Event processing requires an events binding",
                    path,
                    location,
                )
            if collection == "services" and family != "monitored_service":
                report.add(
                    "error",
                    "block.service",
                    "blocks",
                    "Only monitored_service is supported as an auxiliary service",
                    path,
                    location,
                )
            if family == "report_publication":
                try:
                    config = publication_config(config, contracts)
                except SynapsyError as exc:
                    report.add(
                        "error", "block.publication", "blocks", str(exc), path, location + "/config"
                    )
                    continue
            if family == "bounded_investigation":
                child = workflow.get("child_workflows", {}).get(identifier, {})
                if not child:
                    report.add(
                        "error",
                        "block.child_workflow",
                        "blocks",
                        "Investigation requires an explicit Core child_workflows declaration",
                        path,
                        location,
                    )
                for key, child_key in (
                    ("max_rounds", "max_rounds"),
                    ("max_tasks_per_round", "max_steps_per_round"),
                ):
                    if key in config and child.get(child_key) != config[key]:
                        report.add(
                            "error",
                            "block.child_limits",
                            "blocks",
                            "Block and Core investigation limits disagree",
                            path,
                            location,
                        )
                    if child_key in child:
                        config[key] = child[child_key]
            for error in Draft202012Validator(
                definition["config_schema"], registry=Registry()
            ).iter_errors(config):
                report.add(
                    "error",
                    "block.config",
                    "blocks",
                    schema_message(error),
                    path,
                    location + "/config" + pointer(error.absolute_path),
                )
            required_hooks = set(definition.get("required_hooks", []))
            if family == "controlled_operation" and config.get("transport") == "async_device":
                required_hooks.add("cancel")
            for hook in required_hooks - set(hooks):
                report.add(
                    "error",
                    "block.required_hook",
                    "blocks",
                    f"Missing required domain hook: {hook}",
                    path,
                    location + "/hooks",
                )
            for hook in set(hooks) - required_hooks - set(definition.get("optional_hooks", [])):
                report.add(
                    "error",
                    "block.unknown_hook",
                    "blocks",
                    f"Unsupported hook: {hook}",
                    path,
                    location + "/hooks",
                )
            for adapter in set(adapters) - set(definition.get("capabilities", [])):
                report.add(
                    "error",
                    "block.unknown_adapter",
                    "blocks",
                    f"Unsupported capability adapter: {adapter}",
                    path,
                    location + "/adapters",
                )
            for requirement in requirements_for(instance["uses"], config, adapters):
                name = requirement.name
                if requirement.component not in components and requirement.skill not in skills:
                    report.add(
                        "error",
                        "block.dependency",
                        "dependencies",
                        f"Default {family} implementation requires {name} in "
                        f"dependencies.{requirement.field}: {requirement.reason}",
                        path,
                        location,
                        f"Declare {name}, or supply adapters.{requirement.unless_adapter}",
                    )
            if family == "controlled_operation":
                if config.get("transport") == "async_device" and adapters:
                    report.add(
                        "error",
                        "block.native_adapters",
                        "blocks",
                        "Native async devices cannot declare capability adapters",
                        path,
                        location,
                    )
                elif config.get("transport") != "async_device" and not {
                    "device_state",
                    "command",
                }.issubset(adapters):
                    report.add(
                        "error",
                        "block.device_adapters",
                        "blocks",
                        "Controlled operation requires device_state and command adapters",
                        path,
                        location,
                    )
            limits = instance.get("limits", {})
            step = step_ids.get(identifier, {}) if collection == "steps" else {}
            supervised = workflow.get("execution", {}).get("supervision") == "activity"
            # A monitored service has no elapsed limit, nor does an activity-supervised step.
            if (
                "timeout_seconds" not in limits
                and "timeout_seconds" not in step.get("control", {})
                and family != "monitored_service"
                and not supervised
            ):
                report.add(
                    "error",
                    "block.timeout",
                    "blocks",
                    "Declare a finite block attempt timeout",
                    path,
                    location + "/limits",
                )
            if definition.get("capabilities") and "max_calls" not in limits:
                report.add(
                    "warning",
                    "block.call_limit",
                    "blocks",
                    "Declare an explicit capability call limit",
                    path,
                    location + "/limits",
                )
            for config_key in ("response_schema",):
                if config_key in config:
                    check_embedded_schema(
                        config[config_key], report, path, location + "/config/" + config_key
                    )
            for schema_key in ("input_schema", "output_schema"):
                if schema_key in instance:
                    check_embedded_schema(
                        instance[schema_key], report, path, location + "/" + schema_key
                    )
            for input_path, ref in walk_json(instance.get("inputs", {})):
                if isinstance(ref, dict) and "$ref" in ref:
                    target = location + "/inputs" + pointer(input_path)
                    if ref["$ref"] == "upstream":
                        upstream = ref.get("step_id")
                        if not isinstance(upstream, str) or upstream not in ancestors.get(
                            identifier, set()
                        ):
                            report.add(
                                "error",
                                "block.upstream",
                                "blocks",
                                "Upstream input must reference an ancestor in the workflow DAG",
                                path,
                                target,
                            )
                    elif ref["$ref"] not in {"run_input", "config"}:
                        report.add(
                            "error",
                            "block.input_reference",
                            "blocks",
                            "Unsupported block input reference",
                            path,
                            target,
                        )
                    if "path" in ref and (
                        not isinstance(ref["path"], list)
                        or any(not isinstance(part, str) for part in ref["path"])
                    ):
                        report.add(
                            "error",
                            "block.input_path",
                            "blocks",
                            "Block reference path must be an array of strings",
                            path,
                            target,
                        )
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", identifier):
                report.add(
                    "error",
                    "block.id",
                    "blocks",
                    "Invalid block instance identifier",
                    path,
                    location,
                )
    report.metrics["block_instances"] = count
