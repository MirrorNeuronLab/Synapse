"""Read an existing blueprint: its files, components and current workflow."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

from packaging.version import InvalidVersion
from pydantic import ValidationError

from ..catalog import Catalog
from ..checks.dependencies import version_constraint
from ..checks.dynamics import auto_fix_enabled, dynamic_enabled
from ..checks.policy import step_policies
from ..io import EXCLUDED, SynapsyError, fingerprint, package_files, relative_path, walk_json
from ..models import BlueprintPlan, Topology

# Finder writes this file by itself, so it is never part of a change.
IGNORED = ".DS_Store"
HIDDEN_ALLOWED = {".gitignore", ".env.example", ".python-version", ".gitkeep", ".dockerignore"}


@dataclass(frozen=True)
class Changes:
    added: list[str]
    changed: list[str]
    removed: list[str]

    def __bool__(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def to_dict(self) -> dict[str, list[str]]:
        return asdict(self)


def _files(root: Path) -> list[Path]:
    if root.is_symlink() or not root.is_dir():
        raise SynapsyError(f"Not a blueprint folder: {root}")
    files = [path for path in package_files(root) if path.name != IGNORED]
    for path in files:
        if path.is_symlink():
            raise SynapsyError(
                f"Package symlinks are not allowed: {path.relative_to(root).as_posix()}"
            )
    return files


def snapshot(root: Path) -> dict[str, str]:
    """Every package file with a digest of its bytes and whether it is executable."""
    result = {}
    for path in _files(root):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        executable = "+x" if path.stat().st_mode & 0o111 else ""
        result[path.relative_to(root).as_posix()] = digest + executable
    return result


def version_of(files: dict[str, str]) -> str:
    """One value for a whole snapshot, to notice that a blueprint changed meanwhile."""
    return fingerprint(files)


def copy_package(root: Path, destination: Path) -> dict[str, str]:
    """Copy the package files byte for byte into a new folder; returns the copy's snapshot."""
    destination.mkdir()
    for path in _files(root):
        target = destination / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return snapshot(destination)


def compare(before: dict[str, str], after: dict[str, str]) -> Changes:
    return Changes(
        added=sorted(set(after) - set(before)),
        changed=sorted(name for name in set(after) & set(before) if after[name] != before[name]),
        removed=sorted(set(before) - set(after)),
    )


def writable_path(value: str) -> str:
    """A package path an update may touch: not hidden, generated or outside the package."""
    relative_path(value)
    for part in value.split("/"):
        if part in EXCLUDED or (part.startswith(".") and part not in HIDDEN_ALLOWED):
            raise SynapsyError(f"An update cannot write this path: {value}")
    return value


def _purpose(record: dict, identifier: str) -> str:
    for key in ("goal", "objective", "purpose", "description", "label", "name"):
        if isinstance(record.get(key), str) and record[key].strip():
            return record[key]
    return identifier


def _template_list(value: dict) -> list[dict]:
    return [
        {"id": identifier, "purpose": _purpose(template, identifier)}
        for identifier, template in (value.get("templates") or {}).items()
    ]


def current_topology(plan: BlueprintPlan) -> Topology:
    """The existing workflow in the form that drafts use.

    Any step that is neither a block nor a motif is the blueprint's own code: a handler.
    """
    workflow = plan.workflow
    try:
        return _topology(plan, workflow)
    except ValidationError as exc:
        places = ["/" + "/".join(map(str, item["loc"])) for item in exc.errors()]
        raise SynapsyError(
            "Cannot describe the existing workflow; correct it first at " + ", ".join(places[:10])
        ) from exc
    except (KeyError, TypeError, AttributeError) as exc:
        raise SynapsyError(
            "Cannot describe the existing workflow; run synapsy verify and correct it first"
        ) from exc


def _topology(plan: BlueprintPlan, workflow: dict) -> Topology:
    blocks = plan.extensions.get("mn.blocks")
    instances = blocks.document.get("steps", {}) if blocks else {}
    motifs = [
        {
            "uses": item["uses"],
            "slots": {slot: binding["step"] for slot, binding in item["bindings"].items()},
        }
        for item in workflow.get("motifs", [])
    ]
    bound = {step: item["uses"] for item in motifs for step in item["slots"].values()}
    edges = workflow.get("edges", [])
    policies = step_policies(workflow, plan.execution)
    steps = []
    for step in workflow["steps"]:
        identifier = step["id"]
        needs = step.get("needs", [edge["from"] for edge in edges if edge["to"] == identifier])
        if identifier in instances:
            implementation, uses = "block", instances[identifier]["uses"]
        elif identifier in bound:
            implementation, uses = "motif", bound[identifier]
        else:
            implementation, uses = "handler", None
        steps.append(
            {
                "id": identifier,
                "needs": list(needs),
                "purpose": _purpose(step, identifier),
                "implementation": implementation,
                "uses": uses,
                "policy": {"name": policies[identifier], "reason": "Already part of this blueprint"}
                if policies.get(identifier)
                else None,
            }
        )
    dynamic = auto_fix = None
    if dynamic_enabled(workflow):
        value = workflow["dynamic"]
        dynamic = {
            "reason": "Already part of this blueprint",
            "templates": _template_list(value),
            "regions": [
                {key: item.get(key) for key in ("id", "strategy", "controller", "exit")}
                | {"templates": item["templates"]}
                for item in value["regions"]
            ],
        }
    if auto_fix_enabled(workflow):
        value = workflow["auto_fix"]
        auto_fix = {
            "reason": "Already part of this blueprint",
            "actions": value["actions"],
            "steps": value.get("steps") or [],
            "templates": _template_list(value),
        }
    return Topology.model_validate(
        {"steps": steps, "motifs": motifs, "dynamic": dynamic, "auto_fix": auto_fix}
    )


def declared_components(plan: BlueprintPlan, catalog: Catalog) -> list[dict]:
    """Each declared package and skill beside what the catalog offers now."""
    result = []
    for field, default in (("packages", "package"), ("skills", "skill")):
        for record in plan.dependencies.get(field, []):
            if not isinstance(record, dict) or not isinstance(record.get("name"), str):
                continue
            kind = "public_skill" if record.get("type") == "agent_skill" else default
            entry = catalog.find(kind, record["name"])
            item = {"field": field, "name": record["name"], "declared": record.get("version")}
            if entry is None:
                result.append({**item, "catalog": None})
                continue
            item.update(kind=entry.kind, id=entry.id, catalog=entry.version)
            if entry.metadata.get("superseded_by"):
                item["superseded_by"] = entry.metadata["superseded_by"]
            elif entry.version and record.get("version") and kind != "public_skill":
                try:
                    accepted = version_constraint(record["version"])
                    item["accepts_catalog_version"] = accepted.contains(
                        entry.version, prereleases=True
                    )
                except (SynapsyError, InvalidVersion):
                    item["accepts_catalog_version"] = False
            result.append(item)
    return result


def components_in_use(plan: BlueprintPlan, catalog: Catalog) -> set[tuple[str, str]]:
    """Catalog entries the blueprint already names, to show their full definitions."""
    used = {
        (item["kind"], item["id"])
        for item in declared_components(plan, catalog)
        if item["catalog"] is not None
    }
    references = {
        entry.metadata.get("uses", entry.id): (entry.kind, entry.id)
        for entry in catalog.entries
        if entry.kind in {"block", "motif"}
    }
    documents = [plan.workflow, plan.execution, plan.dependencies]
    documents += [item.document for item in plan.extensions.values()]
    for document in documents:
        for _, value in walk_json(document):
            if isinstance(value, str) and value in references:
                used.add(references[value])
    return used


def public_skills(plan: BlueprintPlan) -> set[str]:
    return {
        record["name"]
        for record in plan.dependencies.get("skills", [])
        if isinstance(record, dict) and record.get("type") == "agent_skill"
    }
