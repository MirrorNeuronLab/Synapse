"""Fresh catalog discovery from data files, package metadata and the SDK block API."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from packaging.utils import canonicalize_name

from .io import SynapsyError, fingerprint, package_path, parse_json, read_json, read_text


@dataclass(frozen=True)
class Entry:
    kind: str
    id: str
    description: str
    source: str
    version: str = ""
    distribution: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Catalog:
    entries: list[Entry]
    sdk_root: Path | None = None
    notes: list[str] = field(default_factory=list)

    def of_kind(self, kind: str) -> list[Entry]:
        return [item for item in self.entries if item.kind == kind]

    def find(self, kind: str, identifier: str) -> Entry | None:
        matches = [
            item
            for item in self.of_kind(kind)
            if identifier in (item.id, item.distribution)
            or (kind == "skill" and identifier == item.metadata.get("wit", {}).get("name"))
        ]
        if not matches:
            matches = [
                item
                for item in self.of_kind(kind)
                if canonicalize_name(identifier) == canonicalize_name(item.distribution or item.id)
            ]
        return matches[0] if matches else None

    @property
    def fingerprint(self) -> str:
        return fingerprint([entry.to_dict() for entry in self.entries])

    def to_dict(self) -> dict[str, Any]:
        return {
            "catalog_version": "synapsy.catalog.v1",
            "fingerprint": self.fingerprint,
            "notes": self.notes,
            "entries": [item.to_dict() for item in self.entries],
        }

    def rank(self, brief: str, kind: str, limit: int = 10) -> list[Entry]:
        words = set(re.findall(r"[a-z0-9]+", brief.lower())) - {
            "a",
            "the",
            "and",
            "to",
            "for",
            "of",
            "with",
            "in",
            "build",
            "create",
        }

        def score(entry: Entry) -> int:
            tokens = set(re.findall(r"[a-z0-9]+", (entry.id + " " + entry.description).lower()))
            return len(tokens & words)

        return sorted(self.of_kind(kind), key=lambda entry: (-score(entry), entry.id))[:limit]


def discover_workspace(start: Path | None = None) -> Path | None:
    for path in ((start or Path.cwd()).resolve(), *(start or Path.cwd()).resolve().parents):
        if (path / "mn-python-sdk").is_dir() or (path / "mn-agents").is_dir():
            return path
    return None


@lru_cache(maxsize=64)
def _scm_version(root: str) -> str:
    from setuptools_scm import get_version

    try:
        return get_version(root=root, local_scheme="no-local-version")
    except (LookupError, ValueError):
        return ""


def _project(path: Path) -> tuple[dict[str, Any], str]:
    try:
        data = tomllib.loads(read_text(path / "pyproject.toml"))
    except tomllib.TOMLDecodeError as exc:
        raise SynapsyError(f"Invalid pyproject.toml: {path}") from exc
    project = data.get("project", {})
    if not isinstance(project, dict):
        raise SynapsyError(f"Expected project metadata table: {path}")
    version = project.get("version", "")
    if not version and "version" in project.get("dynamic", []):
        scm = data.get("tool", {}).get("setuptools_scm", {})
        version = _scm_version(str((path / scm.get("root", ".")).resolve()))
    return project, str(version)


def discover_agents(root: Path) -> list[Entry]:
    index = root / "index.json"
    if index.exists():
        data = read_json(index)
        if not isinstance(data.get("agents"), list):
            raise SynapsyError(f"Expected agents array in {index}")
        paths = [
            package_path(root, item["resource_path"])
            for item in data["agents"]
            if isinstance(item, dict) and isinstance(item.get("resource_path"), str)
        ]
        if len(paths) != len(data["agents"]):
            raise SynapsyError(f"Every agent index entry requires resource_path: {index}")
    else:
        paths = sorted(root.glob("*/src/*/resources/agent.json"))
    result = []
    for path in paths:
        data = read_json(path)
        identifier = data.get("agent_id") or data.get("template_id")
        if not isinstance(identifier, str):
            raise SynapsyError(f"Missing agent identity: {path}")
        package = next(
            (
                parent
                for parent in path.parents
                if (parent / "pyproject.toml").is_file() and parent.is_relative_to(root)
            ),
            None,
        )
        project, version = _project(package) if package else ({}, "")
        python_metadata = data.get("python", {})
        if not isinstance(python_metadata, dict):
            raise SynapsyError(f"Agent python metadata must be an object: {path}")
        distribution = python_metadata.get("distribution") or project.get("name", "")
        result.append(
            Entry(
                "agent",
                identifier,
                data.get("description", ""),
                str(path),
                version,
                distribution,
                data,
            )
        )
    return result


def discover_projects(root: Path, kind: str) -> list[Entry]:
    paths = [root] if (root / "pyproject.toml").exists() else []
    paths.extend(path.parent for path in sorted(root.glob("*/pyproject.toml")))
    if kind == "package":
        paths.extend(path.parent for path in sorted(root.glob("packages/*/pyproject.toml")))
    result = []
    for path in paths:
        project, version = _project(path)
        name = project.get("name")
        if not isinstance(name, str):
            raise SynapsyError(f"Missing project name: {path}")
        metadata = {
            "dependencies": project.get("dependencies", []),
            "entry_points": project.get("entry-points", {}),
            "requires_python": project.get("requires-python", ""),
        }
        module_roots = [path / "src"] if (path / "src").is_dir() else [path]
        metadata["modules"] = sorted(
            {
                child.stem
                for module_root in module_roots
                for child in module_root.iterdir()
                if not child.name.startswith(".")
                and (
                    (child.is_dir() and (child / "__init__.py").is_file())
                    or (
                        child.is_file()
                        and child.suffix == ".py"
                        and child.stem not in {"setup", "conftest"}
                    )
                )
                and child.name != "tests"
            }
        )
        # Public package documentation helps a planner use newly discovered skills.
        readme = path / "README.md"
        if readme.exists() and readme.stat().st_size <= 256 * 1024:
            metadata["documentation"] = read_text(readme, 256 * 1024)[:12000]
        manifest = path / "wasm" / "Cargo.toml"
        if kind == "skill" and manifest.is_file():
            crate = tomllib.loads(read_text(manifest, 64 * 1024)).get("package", {})
            if crate.get("name") != path.name or not isinstance(crate.get("version"), str):
                raise SynapsyError(f"Invalid WIT skill package: {manifest}")
            metadata["wit"] = {
                "name": crate["name"],
                "version": crate["version"],
                "target": "wasm32-wasip3",
            }
        result.append(
            Entry(kind, name, project.get("description", ""), str(path), version, name, metadata)
        )
    return result


def discover_blueprints(root: Path) -> list[Entry]:
    if (root / "manifest.json").is_file():
        paths = [root]
    elif (root / "index.json").is_file():
        names = read_json(root / "index.json", object_only=False)
        if (
            not isinstance(names, list)
            or any(not isinstance(item, str) for item in names)
            or len(set(names)) != len(names)
        ):
            raise SynapsyError(f"Blueprint index must be a distinct list of package paths: {root}")
        paths = [package_path(root, name) for name in names]
    else:
        paths = [path.parent for path in sorted(root.glob("*/manifest.json"))]
    result = []
    for path in paths:
        data = read_json(package_path(path, "manifest.json"))
        if (
            not isinstance(data.get("id"), str)
            or data.get("$schema")
            != "https://mirrorneuron.io/schemas/blueprint/v1/manifest.schema.json"
        ):
            raise SynapsyError(f"Reference is not a canonical format-v1 blueprint: {path}")
        result.append(
            Entry(
                "blueprint",
                data["id"],
                data.get("description", ""),
                str(path),
                data.get("version", ""),
                metadata=data,
            )
        )
    return result


def discover_blocks(sdk_root: Path) -> list[Entry]:
    """Invoke the trusted SDK's public data-only catalog in an isolated process."""
    source = sdk_root / "packages/blueprint-blocks/src"
    common = sdk_root / "packages/common/src"
    if not (source / "mn_blueprint_blocks/catalog.py").is_file():
        raise SynapsyError("Configured SDK has no public blueprint-blocks catalog")
    script = "import sys,json; sys.path[:0]=sys.argv[1:]; from mn_blueprint_blocks import catalog; print(json.dumps(catalog()))"
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script, str(source), str(common)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SynapsyError(
            "Could not read the configured SDK block catalog within 20 seconds"
        ) from exc
    if result.returncode:
        raise SynapsyError(
            "Configured SDK block catalog could not load; install its declared data-only dependencies in the synapsy environment"
        )
    data = parse_json(result.stdout)
    return block_entries(data, str(source / "mn_blueprint_blocks/catalog.py"))


def block_entries(data: Any, source: str) -> list[Entry]:
    if not isinstance(data, list) or any(
        not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or not isinstance(item.get("config_schema"), dict)
        for item in data
    ):
        raise SynapsyError(
            f"Block catalog requires definitions with id and config_schema: {source}"
        )
    for item in data:
        try:
            Draft202012Validator.check_schema(item["config_schema"])
        except SchemaError as exc:
            raise SynapsyError(f"Invalid block configuration schema: {item['id']}") from exc
        for key in ("required_hooks", "optional_hooks", "capabilities"):
            values = item.get(key, [])
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise SynapsyError(f"Block {key} must be a list of names: {item['id']}")
    return [
        Entry("block", item["id"], item.get("summary", ""), source, metadata=item) for item in data
    ]


def load_catalog(workspace: Path | None = None, config_path: Path | None = None) -> Catalog:
    _scm_version.cache_clear()
    config = read_json(config_path) if config_path else {}
    allowed = {"sdk", "agents", "skills", "blueprints", "blocks"}
    if set(config) - allowed:
        raise SynapsyError(
            "Unknown catalog config field; expected sdk, agents, skills, blueprints, blocks"
        )
    anchor = config_path.resolve().parent if config_path else Path.cwd()
    root = workspace.expanduser().resolve() if workspace else discover_workspace()
    if workspace and not root.is_dir():
        raise SynapsyError(f"Workspace does not exist: {root}")

    def configured(key: str, default: list[Path]) -> list[Path]:
        values = config.get(key)
        if values is None:
            return default
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise SynapsyError(f"Catalog {key} must be a list of paths")
        paths = [(anchor / Path(value).expanduser()).resolve() for value in values]
        for path in paths:
            if not path.exists():
                raise SynapsyError(f"Configured catalog path does not exist: {path}")
        return paths

    sdk = config.get("sdk")
    if sdk is not None and not isinstance(sdk, str):
        raise SynapsyError("Catalog sdk must be a directory path")
    sdk_root = (
        (anchor / Path(sdk).expanduser()).resolve()
        if sdk
        else (root / "mn-python-sdk" if root and (root / "mn-python-sdk").is_dir() else None)
    )
    snapshot = read_json(Path(str(files("synapsy").joinpath("data/catalog.json"))))
    entries = []
    notes = []
    for key, kind, folder, discover in (
        ("agents", "agent", "mn-agents", discover_agents),
        ("skills", "skill", "mn-skills", lambda path: discover_projects(path, "skill")),
        ("blueprints", "blueprint", "mn-blueprints", discover_blueprints),
    ):
        defaults = [root / folder] if root and (root / folder).is_dir() else []
        paths = configured(key, defaults)
        if paths:
            for path in paths:
                entries.extend(discover(path))
        elif key not in config:
            entries.extend(Entry(**item) for item in snapshot["entries"] if item["kind"] == kind)
            notes.append(
                f"{key}: using the bundled versioned reference catalog; configure paths to discover current packages"
            )
    if sdk_root:
        if not sdk_root.is_dir():
            raise SynapsyError(f"Configured SDK does not exist: {sdk_root}")
        entries.extend(discover_projects(sdk_root, "package"))
        entries.extend(discover_blocks(sdk_root))
    else:
        entries.extend(
            Entry(**item) for item in snapshot["entries"] if item["kind"] in {"package", "block"}
        )
        notes.append("SDK/blocks: using the bundled versioned reference catalog")
    for path in configured("blocks", []):
        entries.extend(block_entries(read_json(path, object_only=False), str(path)))
    seen = set()
    for entry in entries:
        key = (entry.kind, entry.id)
        if key in seen:
            raise SynapsyError(f"Duplicate catalog identity: {entry.kind} {entry.id}")
        seen.add(key)
    return Catalog(sorted(entries, key=lambda entry: (entry.kind, entry.id)), sdk_root, notes)
