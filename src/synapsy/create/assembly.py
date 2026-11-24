"""Render a typed plan into blueprint package files."""

from __future__ import annotations

import re
from pathlib import Path

from ..io import (
    MAX_DOCUMENT,
    SynapsyError,
    json_text,
    package_path,
    relative_path,
)
from ..models import BlueprintPlan
from ..schemas import SCHEMA_ROOT, SchemaBundle


def assemble(plan: BlueprintPlan, root: Path) -> None:
    """Only writes a new private staging directory; never runs proposed code."""
    if (
        any(path.startswith("payloads/") and path.endswith((".py", ".sh")) for path in plan.files)
        and not plan.sandbox.strip()
    ):
        raise SynapsyError(
            "Executable payloads require an explicit sandbox note in the composition plan"
        )
    documents = {}
    manifest = {
        "$schema": SCHEMA_ROOT + "manifest.schema.json",
        "id": plan.id,
        "name": plan.name,
        "tagline": plan.tagline,
        "version": plan.version,
        "description": plan.description,
    }
    for key in ("payload_api", "license", "terms"):
        if getattr(plan, key) is not None:
            manifest[key] = getattr(plan, key)
    for role in ("workflow", "execution", "contracts", "config", "dependencies"):
        path = plan.document_paths.get(
            role, "config/default.json" if role == "config" else role + ".json"
        )
        relative_path(path)
        if path in documents or path in {"manifest.json", "README.md", "SPEC.md"}:
            raise SynapsyError("Document roles must have distinct paths")
        manifest[role] = path
        value = dict(getattr(plan, role))
        if role != "config":
            value["$schema"] = SCHEMA_ROOT + role + ".schema.json"
        documents[path] = json_text(value)
    if plan.extensions:
        manifest["extensions"] = {}
        for key, spec in plan.extensions.items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+", key):
                raise SynapsyError("Invalid extension registration name")
            path = spec.file or f"extensions/{key}.json"
            relative_path(path)
            if path in documents or path in {"manifest.json", "README.md", "SPEC.md"}:
                raise SynapsyError("Extension roles must have distinct paths")
            manifest["extensions"][key] = {"file": path, "required": spec.required}
            value = dict(spec.document)
            if key.startswith("mn."):
                value["$schema"] = SchemaBundle.identifier(key)
            documents[path] = json_text(value)
    documents["manifest.json"] = json_text(manifest)
    documents["README.md"] = _readme(plan)
    documents["SPEC.md"] = _spec(plan)
    for path, text in plan.files.items():
        relative_path(path)
        if (
            path in documents
            and path not in {"README.md", "SPEC.md"}
            or any(
                part.startswith(".")
                and part not in {".gitignore", ".env.example", ".python-version", ".gitkeep"}
                for part in path.split("/")
            )
            or any(
                part in {"node_modules", "build", "dist", "__pycache__"} for part in path.split("/")
            )
        ):
            raise SynapsyError(
                f"Plan asset attempts to replace an owned document or hidden path: {path}"
            )
        if len(text.encode()) > MAX_DOCUMENT:
            raise SynapsyError(f"Plan asset exceeds 4 MiB: {path}")
        documents[path] = text
    if sum(len(text.encode()) for text in documents.values()) > 16 * MAX_DOCUMENT:
        raise SynapsyError("Generated package text exceeds 64 MiB")
    for relative, text in sorted(documents.items()):
        path = package_path(root, relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _readme(plan: BlueprintPlan) -> str:
    return f"""# {plan.name}

{plan.tagline}

{plan.description}

## Inspect and verify

```sh
synapsy verify . --strict
synapsy verify . --compile --python /path/to/runtime/python
python -m pytest tests
```

Install the declared SDK, agents, and skills in your MirrorNeuron environment.
Review the manifest's config document, the role documents, and domain payloads before use.
Configure named runtime models through `mn.llm` and your runtime environment.
The model used by Synapsy to author this package is separate from runtime models.
The generated files do not contain provider credentials.

Submit through the installed MirrorNeuron CLI (`mn blueprint run <folder>`) after
the package compiles and domain tests pass. Synapsy does not schedule workflows.
Static verification does not establish model quality, service availability, or
successful live execution. See `.synapsy/verification.json` for the actual checks.

## Inputs and results

`contracts.json` owns the input and output contracts; workflow dependencies are
in `workflow.json`. Provide real input through the runtime's input configuration.
Any files in `examples/` are synthetic examples, not observed runtime output.

## Verification boundaries

{plan.sandbox or "Review executable hooks and declare their isolation and side-effect policy before live execution."}
"""


def _spec(plan: BlueprintPlan) -> str:
    criteria = (
        "\n".join("- " + item for item in plan.acceptance)
        or "- Validate input/output contracts and domain behavior before live use."
    )
    references = (
        "\n".join("- " + item for item in plan.references)
        or "- Selected catalog entries are recorded in the composition plan."
    )
    return f"# {plan.name}: design\n\n## Goal\n\n{plan.description}\n\n## Composition\n\n{plan.rationale}\n\n## References\n\n{references}\n\n## Acceptance criteria\n\n{criteria}\n\n## Sandbox and permissions\n\n{plan.sandbox or 'No additional execution boundary was supplied; review before adding code or shell actions.'}\n\n## Qualification\n\nFile structure and contracts are checked deterministically. SDK compilation is opt-in. Live model, service, hardware, and domain evaluation are separate qualification gates. MirrorNeuron owns workflow scheduling and resource allocation.\n"
