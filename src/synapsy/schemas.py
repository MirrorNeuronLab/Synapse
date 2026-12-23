"""Use one explicit schema bundle; never retrieve schemas over the network."""

from __future__ import annotations

import ast
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from .io import SynapsyError, fingerprint, read_json, read_text

SCHEMA_ROOT = "https://mirrorneuron.io/schemas/blueprint/v1/"


def sdk_contracts_root(sdk_root: Path) -> Path:
    """Data-only contracts inside the unified ``mn-sdk`` Python project."""
    return sdk_root / "mn_sdk/contracts"


def authoring_contract(sdk_root: Path) -> dict:
    """Read the SDK's literal public API contract without importing runtime code."""

    def constant(path: Path, name: str):
        tree = ast.parse(read_text(path))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name for target in node.targets
            ):
                try:
                    return ast.literal_eval(node.value)
                except (ValueError, TypeError) as exc:
                    raise SynapsyError(
                        f"SDK {name} must expose a data-only authoring contract"
                    ) from exc
        raise SynapsyError(f"SDK public authoring contract is missing {name}")

    return {
        "exports": constant(sdk_root / "mn_sdk/blueprint/_api.py", "EXPORTS"),
        "runners": constant(sdk_contracts_root(sdk_root) / "workflows/runners.py", "RUNNERS"),
        # Retired runner, template and stereotype names with their replacements.
        "renamed": constant(sdk_contracts_root(sdk_root) / "workflows/runners.py", "RENAMED"),
    }


class SchemaBundle:
    def __init__(self, sdk_root: Path | None = None):
        root = (
            sdk_contracts_root(sdk_root) / "blueprints/schemas"
            if sdk_root
            else Path(str(files("synapsy").joinpath("data/schemas")))
        )
        if not root.is_dir():
            raise SynapsyError(f"SDK schema directory does not exist: {root}")
        self.source = (
            str(root)
            if sdk_root
            else "bundled SDK format-v1 snapshot (see synapsy/data/provenance.json)"
        )
        self.schemas = {}
        resources = []
        for path in sorted(root.rglob("*.schema.json")):
            data = read_json(path)
            identifier = data.get("$id")
            if not isinstance(identifier, str) or identifier in self.schemas:
                raise SynapsyError(f"Missing or duplicate schema identifier: {path.name}")
            Draft202012Validator.check_schema(data)
            self.schemas[identifier] = data
            resources.append((identifier, Resource.from_contents(data)))
        self.registry = Registry().with_resources(resources)
        # Whether each MirrorNeuron skill works without the internet once installed.
        self.air_gapped = read_json(root / "skills-air-gapped.json")
        self.authoring = (
            authoring_contract(sdk_root)
            if sdk_root
            else read_json(Path(str(files("synapsy").joinpath("data/authoring.json"))))
        )
        for role in ("manifest", "workflow", "execution", "contracts", "dependencies"):
            if self.identifier(role) not in self.schemas:
                raise SynapsyError(f"SDK schema bundle is missing {role}")

    @staticmethod
    def identifier(role: str) -> str:
        return (
            SCHEMA_ROOT
            + ("extensions/" + role.removeprefix("mn.") if role.startswith("mn.") else role)
            + ".schema.json"
        )

    def supports(self, role: str) -> bool:
        return self.identifier(role) in self.schemas

    @property
    def fingerprint(self) -> str:
        return fingerprint(
            {
                "schemas": self.schemas,
                "authoring": self.authoring,
                "air_gapped": self.air_gapped,
            }
        )

    def errors(self, value: Any, role: str):
        data = self.schemas[self.identifier(role)]
        return sorted(
            Draft202012Validator(data, registry=self.registry).iter_errors(value),
            key=lambda error: str(list(error.absolute_path)),
        )


def schema_message(error: Any) -> str:
    """Never echo an instance: malformed documents may contain credentials."""
    if error.validator == "required":
        return "Missing required field(s): " + ", ".join(
            key for key in error.validator_value if key not in error.instance
        )
    if error.validator == "additionalProperties":
        return "Unknown field(s); use a registered extension for additional descriptors"
    if error.validator in {
        "maxLength",
        "minLength",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "exclusiveMinimum",
    }:
        return f"Violates {error.validator}={error.validator_value}"
    if error.validator == "type":
        return f"Expected {error.validator_value}"
    if error.validator == "const":
        return "Unsupported schema identifier or constant"
    return f"Does not satisfy {error.validator} constraint"
