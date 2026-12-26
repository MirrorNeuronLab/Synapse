"""Fresh catalog discovery from data files, package metadata and the SDK block API."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from packaging.utils import canonicalize_name

from .io import SynapsyError, fingerprint, package_path, parse_json, read_json, read_text

SDK_PROJECT = "mn-sdk"
# The one SDK distribution blueprints declare; its extras select components.
SDK_PACKAGE = "mn-sdk"
# Its earlier name. Published blueprints may still declare it and the component
# distributions, so they stay in the catalog, marked superseded, for verification only.
LEGACY_SDK_PACKAGE = "mirrorneuron-python-sdk"
# Kinds the SDK project supplies.
SDK_KINDS = ("package", "block", "public_skill")
KINDS = ("agent", "motif", "skill", *SDK_KINDS, "blueprint")
# The release list beside a source checkout. Packages are published under their own
# numbers, so neither a Git tag nor a source version says what can be installed.
RELEASE_LIST = Path("mn-deploy/package-index/python-packages.toml")
NEVER_RELEASED = "0.0.0"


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
    # Source roots, when a single local checkout supplied the kind (for SDK subprocesses).
    motifs_root: Path | None = None
    skills_root: Path | None = None

    def of_kind(self, kind: str) -> list[Entry]:
        return [item for item in self.entries if item.kind == kind]

    @property
    def current(self) -> list[Entry]:
        """Entries a new blueprint may select: published, and not superseded by the SDK."""
        return [
            item
            for item in self.entries
            if "superseded_by" not in item.metadata and "unpublished" not in item.metadata
        ]

    def find(self, kind: str, identifier: str) -> Entry | None:
        if kind == "agent":
            identifier = agent_identity(identifier)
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
        """Deterministic relevance: entries matching the brief, best first; never padding.

        A query term scores by the strongest field it appears in: identity and names
        (3), description and summaries (2), documentation, hooks and capabilities (1).
        """
        query = terms(brief)
        scored = []
        for entry in self.current:
            if entry.kind != kind:
                continue
            fields = _search_fields(entry)
            score = sum(
                max((weight for weight, words in fields if term in words), default=0)
                for term in query
            )
            if score:
                scored.append((-score, entry.id, entry))
        return [entry for *_, entry in sorted(scored, key=lambda item: item[:2])[:limit]]


def agent_identity(identifier: str) -> str:
    """``mn-agents.<group>.<name>`` is the SDK's other spelling of ``mn-motifs.<group>_<name>``."""
    if identifier.startswith("mn-agents."):
        return "mn-motifs." + identifier.removeprefix("mn-agents.").replace(".", "_")
    return identifier


STOPWORDS = frozenset(
    "a an and are as at be build by can create for from in into is it its of on or "
    "that the then this to use using via with without workflow blueprint".split()
)


def stem(word: str) -> str:
    """A small, predictable stemmer: plural, -ing, -ed and -al endings, then a final e."""
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 6 and word.endswith("al"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


def terms(text: str) -> set[str]:
    return {
        stem(token)
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if token not in STOPWORDS and len(token) > 1
    }


def _search_fields(entry: Entry) -> list[tuple[int, set[str]]]:
    metadata = entry.metadata
    names = " ".join(
        str(value)
        for value in (entry.id, entry.distribution, metadata.get("name"), metadata.get("tagline"))
        if value
    )
    summary = [entry.description, str(metadata.get("summary", ""))]
    graph = metadata.get("graph", {})
    summary += [str(step.get("slot", "")) for step in graph.get("steps", [])]
    detail = [str(metadata.get("documentation", ""))[:4000]]
    for key in ("required_hooks", "optional_hooks", "capabilities"):
        detail += [str(item) for item in metadata.get(key, [])]
    return [(3, terms(names)), (2, terms(" ".join(summary))), (1, terms(" ".join(detail)))]


def discover_workspace(start: Path | None = None) -> Path | None:
    for path in ((start or Path.cwd()).resolve(), *(start or Path.cwd()).resolve().parents):
        if (path / "mn-sdk").is_dir() or (path / "mn-motifs").is_dir():
            return path
    return None


def sdk_project(path: Path) -> Path:
    """Resolve an ``mn-sdk`` checkout (or its ``python`` folder) to the Python project."""
    for candidate in (path, path / "python"):
        manifest = candidate / "pyproject.toml"
        if manifest.is_file():
            if _project(candidate).get("name") == SDK_PROJECT:
                return candidate
    raise SynapsyError(
        f"SDK must be an {SDK_PROJECT} checkout or its python/ project folder: {path}"
    )


def released_versions(checkout: Path) -> dict[str, str] | None:
    """Published version of each distribution, or None when no release list is present."""
    path = checkout.parent / RELEASE_LIST
    if not path.is_file():
        return None
    try:
        packages = tomllib.loads(read_text(path)).get("packages", [])
        return {
            canonicalize_name(item["name"]): item["version"]
            for item in packages
            if item["version"] != NEVER_RELEASED
        }
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise SynapsyError(f"Invalid release list: {path}") from exc


def _release(project: dict[str, Any], released: dict[str, str] | None) -> str:
    """The version to install; empty when it was not published or cannot be known."""
    if released is None:
        return str(project.get("version", ""))
    return released.get(canonicalize_name(str(project.get("name", ""))), "")


def _project(path: Path) -> dict[str, Any]:
    try:
        data = tomllib.loads(read_text(path / "pyproject.toml"))
    except tomllib.TOMLDecodeError as exc:
        raise SynapsyError(f"Invalid pyproject.toml: {path}") from exc
    project = data.get("project", {})
    if not isinstance(project, dict):
        raise SynapsyError(f"Expected project metadata table: {path}")
    return project


MOTIF_REFERENCE = re.compile(r"mn-motifs\.[a-z][a-z0-9_]*@[1-9][0-9]*")
SLOT_FLOWS = {"agent", "parallel", "choice", "fallback", "child_rounds"}
EXPLICIT_FLOWS = {"choice", "fallback"}


def motif_graph(data: Any, source: Path) -> dict[str, Any]:
    """Validate a workflow motif graph with the SDK's template rules."""
    if not isinstance(data, dict) or set(data) - {"steps", "explicit"}:
        raise SynapsyError(f"Workflow motif has unknown fields: {source}")
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise SynapsyError(f"Workflow motif requires steps: {source}")
    slots = []
    for step in steps:
        if (
            not isinstance(step, dict)
            or set(step) != {"slot", "flow", "after"}
            or not isinstance(step["slot"], str)
            or step["flow"] not in SLOT_FLOWS
            or not isinstance(step["after"], list)
        ):
            raise SynapsyError(f"Workflow motif steps require slot, flow and after: {source}")
        slots.append(step["slot"])
    if len(set(slots)) != len(slots) or any(
        parent not in slots for step in steps for parent in step["after"]
    ):
        raise SynapsyError(
            f"Workflow motif slots must be distinct and name known parent slots: {source}"
        )
    if "explicit" in data and data["explicit"] not in EXPLICIT_FLOWS:
        raise SynapsyError(f"Unsupported explicit motif flow: {source}")
    return data


def _graph_description(graph: dict[str, Any]) -> str:
    flow = " -> ".join(f"{step['slot']} ({step['flow']})" for step in graph["steps"])
    mode = "compiled or explicit" if "explicit" in graph else "compiled"
    return f"Workflow motif for {mode} execution: {flow}"


def discover_motifs(root: Path) -> list[Entry]:
    """Read agent templates, workflow graphs and handler components from an mn-motifs index.

    Every resource is verified against its pinned SHA-256, as the SDK does.
    Unknown future kinds are skipped rather than guessed at.
    """
    index = root / "index.json"
    data = read_json(index)
    if data.get("schema_version") != "mn-motifs.index.v1" or not isinstance(
        data.get("motifs"), list
    ):
        raise SynapsyError(f"Expected an mn-motifs.index.v1 motifs array in {index}")
    result = []
    for item in data["motifs"]:
        if not isinstance(item, dict) or item.get("kind") not in {"agent", "workflow", "handler"}:
            continue
        kind = item["kind"]
        reference, path, digest = item.get("uses"), item.get("path"), item.get("sha256")
        if not all(isinstance(value, str) for value in (reference, path, digest)):
            raise SynapsyError(f"Every motif requires uses, path and sha256: {index}")
        if not MOTIF_REFERENCE.fullmatch(reference):
            raise SynapsyError(f"Motif reference must pin mn-motifs.<name>@<version>: {reference}")
        resource = package_path(root, path)
        try:
            content = resource.read_bytes()
        except OSError as exc:
            raise SynapsyError(f"Motif {reference} resource is unreadable: {resource}") from exc
        if hashlib.sha256(content).hexdigest() != digest:
            raise SynapsyError(f"Motif {kind} digest does not match the index: {resource}")
        identifier, _, version = reference.rpartition("@")
        if kind == "agent":
            definition = read_json(resource)
            if (
                definition.get("agent_id") != identifier
                or str(definition.get("version")) != version
            ):
                raise SynapsyError(
                    f"Agent template identity does not match {reference}: {resource}"
                )
            result.append(
                Entry(
                    "agent",
                    identifier,
                    definition.get("description", ""),
                    str(resource),
                    version,
                    metadata=definition,
                )
            )
            continue
        metadata: dict[str, Any] = {"motif_kind": kind, "uses": reference, "sha256": digest}
        if kind == "workflow":
            metadata["graph"] = motif_graph(parse_json(content.decode("utf-8")), resource)
            description = _graph_description(metadata["graph"])
        else:
            if not content.startswith(b"\0asm"):
                raise SynapsyError(f"Handler motif is not a WebAssembly component: {resource}")
            description = (
                "Handler motif: pinned WebAssembly callback library "
                f"({identifier.removeprefix('mn-motifs.').replace('_', ' ')})"
            )
        result.append(Entry("motif", identifier, description, str(resource), version, "", metadata))
    return result


FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
WIT_PACKAGE = re.compile(r"^package mirror-neuron:skills@([0-9]+\.[0-9]+\.[0-9]+);", re.MULTILINE)
NODE_SERVICE_GROUP = "mn.microservice.host.v1"


def front_matter(text: str) -> dict[str, str]:
    """Top-level scalar fields of a SKILL.md header.

    Skill descriptions contain unquoted colons, so this is the line format the skill
    catalog writes rather than general YAML; nested values are ignored.
    """
    match = FRONT_MATTER.match(text)
    fields = {}
    for line in match[1].splitlines() if match else ():
        key, separator, value = line.partition(":")
        if separator and key and not key[0].isspace():
            fields[key.strip()] = value.strip().strip("\"'")
    return fields


def _wit_component(path: Path, entry_points: dict[str, Any]) -> dict[str, Any] | None:
    """How a Wasm worker reaches this skill, from its ``wasm/`` component sources."""
    wasm = path / "wasm"
    manifest, interface = wasm / "Cargo.toml", wasm / "skill.wit"
    if manifest.is_file():
        crate = tomllib.loads(read_text(manifest, 64 * 1024)).get("package", {})
        if crate.get("name") != path.name or not isinstance(crate.get("version"), str):
            raise SynapsyError(f"Invalid WIT skill package: {manifest}")
        version = crate["version"]
    elif interface.is_file():
        match = WIT_PACKAGE.search(read_text(interface))
        if not match:
            raise SynapsyError(f"Invalid WIT skill interface: {interface}")
        version = match[1]
    else:
        return None
    component = {"name": path.name, "version": version, "target": "wasm32-wasip3"}
    host, guest = wasm / "host.toml", wasm / "guest.toml"
    if host.is_file():
        data = tomllib.loads(read_text(host, 64 * 1024))
        operations = data.get("operations", {})
        if not isinstance(operations, dict):
            raise SynapsyError(f"Invalid WIT skill operations: {host}")
        capability = path.name.removesuffix("_skill").replace("_", "-")
        component["grants"] = [
            f"skill.{capability}.{operation.replace('_', '-')}" for operation in sorted(operations)
        ]
        if data.get("service"):
            component["runs_in"] = "gpu-container"
        elif NODE_SERVICE_GROUP in entry_points:
            component["runs_in"] = "node-container"
        else:
            component["runs_in"] = "native-python"
    else:
        component["runs_in"] = "wasm-python" if guest.is_file() else "wasm-rust"
    return component


def _wit_only_skills(root: Path) -> list[Entry]:
    """Skills that ship a WIT component and no Python distribution."""
    result = []
    for document in sorted(root.glob("*/SKILL.md")):
        path = document.parent
        if (path / "pyproject.toml").exists():
            continue
        component = _wit_component(path, {})
        if component is None:
            continue
        text = read_text(document, 256 * 1024)
        readme = path / "README.md"
        metadata = {
            "consume_as": ["wit"],
            "documentation": (read_text(readme, 256 * 1024) if readme.is_file() else text)[:12000],
            "wit": component,
        }
        description = front_matter(text).get("description", "")
        result.append(
            Entry(
                "skill", path.name, description, str(path), component["version"], metadata=metadata
            )
        )
    return result


def discover_projects(root: Path, kind: str) -> list[Entry]:
    paths = [root] if (root / "pyproject.toml").exists() else []
    paths.extend(path.parent for path in sorted(root.glob("*/pyproject.toml")))
    result = _wit_only_skills(root) if kind == "skill" else []
    released = released_versions(root)
    for path in paths:
        project = _project(path)
        version = _release(project, released)
        name = project.get("name")
        if not isinstance(name, str):
            raise SynapsyError(f"Missing project name: {path}")
        metadata = {
            "dependencies": project.get("dependencies", []),
            "entry_points": project.get("entry-points", {}),
            "requires_python": project.get("requires-python", ""),
        }
        if not version:
            metadata["unpublished"] = True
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
        description = project.get("description", "")
        if kind == "skill":
            metadata["consume_as"] = ["pip"]
            document = path / "SKILL.md"
            if document.is_file():
                # The skill catalog's own summary names behavior and limits.
                summary = front_matter(read_text(document, 256 * 1024)).get("description")
                description = summary or description
            component = _wit_component(path, metadata["entry_points"])
            if component:
                metadata["wit"] = component
                gpu = component["runs_in"] == "gpu-container"
                metadata["consume_as"] = ["microservice"] if gpu else ["wit", "pip"]
            services = metadata["entry_points"].get(NODE_SERVICE_GROUP)
            if isinstance(services, dict):
                metadata["node_services"] = sorted(services)
        result.append(Entry(kind, name, description, str(path), version, name, metadata))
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


_SDK_SCRIPT = """import json, sys
sys.path[:0] = sys.argv[1:]
from mn_sdk.blocks.catalog import catalog
from mn_sdk.contracts.components.catalog import CATALOG, SDK_COMPONENT_VERSION
from mn_sdk.contracts.dependencies.packages import _SDK_FEATURES
print(json.dumps({
    "features": list(_SDK_FEATURES),
    "blocks": catalog(),
    "version": SDK_COMPONENT_VERSION,
    "components": [
        {"name": n, "distribution": s.distribution, "module": s.module, "version": s.version,
         "extras": list(s.extras)}
        for n, s in CATALOG.items()
    ],
}))
"""


def discover_sdk(sdk_root: Path) -> list[Entry]:
    """Read the SDK's data-only block and component catalogs in an isolated process.

    ``mn-sdk`` is the one distribution new blueprints declare; ``metadata.components``
    and ``metadata.extras`` say what its extras select. The earlier SDK name and the
    per-component distributions follow as superseded entries.
    """
    blocks = sdk_root / "mn_sdk/blocks/catalog.py"
    components = sdk_root / "mn_sdk/contracts/components/catalog.py"
    if not (blocks.is_file() and components.is_file()):
        raise SynapsyError("Configured SDK has no public block or component catalog")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _SDK_SCRIPT, str(sdk_root)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SynapsyError("Could not read the configured SDK catalogs within 20 seconds") from exc
    if result.returncode:
        raise SynapsyError(
            "Configured SDK catalogs could not load; install its declared data-only dependencies in the synapsy environment"
        )
    data = parse_json(result.stdout)
    if not isinstance(data.get("components"), list) or not isinstance(data.get("version"), str):
        raise SynapsyError(f"SDK component catalog is malformed: {components}")
    project = _project(sdk_root)
    checkout = sdk_root.parent if sdk_root.name == "python" else sdk_root
    version = _release(project, released_versions(checkout))
    optional = [item for item in data["components"] if item["name"] != "common"]
    extras = set(data.get("features", [])) | {item["name"] for item in optional}
    extras.update(extra for item in optional for extra in item.get("extras", []))
    packages = [
        Entry(
            "package",
            SDK_PACKAGE,
            project.get("description", ""),
            str(sdk_root),
            version,
            SDK_PACKAGE,
            {
                "modules": ["mn_sdk", "mn_wit_graph"],
                "extras": sorted(extras),
                "components": {item["name"]: item["module"] for item in optional},
                **({} if version else {"unpublished": True}),
            },
        ),
        Entry(
            "package",
            LEGACY_SDK_PACKAGE,
            "Earlier name of mn-sdk",
            str(sdk_root),
            data["version"],
            LEGACY_SDK_PACKAGE,
            {"superseded_by": SDK_PACKAGE},
        ),
    ]
    for item in data["components"]:
        packages.append(
            Entry(
                "package",
                item["distribution"],
                f"SDK {item['name']} component ({item['module']})",
                str(components),
                item["version"],
                item["distribution"],
                {
                    "component": item["name"],
                    "module": item["module"],
                    "superseded_by": SDK_PACKAGE,
                },
            )
        )
    whitelist = sdk_root / "mn_sdk/contracts/public_skills.json"
    public = (
        public_skill_entries(read_json(whitelist), str(whitelist)) if whitelist.exists() else []
    )
    return packages + public + block_entries(data["blocks"], str(blocks))


def public_skill_entries(data: dict[str, Any], source: str) -> list[Entry]:
    """The SDK's whitelist of public Agent Skills, each pinned to a reviewed commit."""
    try:
        return [
            Entry(
                "public_skill",
                item["dependency"]["name"],
                item["use"],
                source,
                item["dependency"]["ref"],
                metadata={
                    key: item[key] for key in ("dependency", "requires", "category", "license")
                },
            )
            for item in data["skills"]
        ]
    except (KeyError, TypeError) as exc:
        raise SynapsyError(f"Public skill whitelist is malformed: {source}") from exc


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
    if sdk:
        configured_sdk = (anchor / Path(sdk).expanduser()).resolve()
        if not configured_sdk.is_dir():
            raise SynapsyError(f"Configured SDK does not exist: {configured_sdk}")
        sdk_root = sdk_project(configured_sdk)
    elif root and (root / SDK_PROJECT).is_dir():
        sdk_root = sdk_project(root / SDK_PROJECT)
    else:
        sdk_root = None
    snapshot = read_json(Path(str(files("synapsy").joinpath("data/catalog.json"))))
    entries = []
    notes = []
    roots: dict[str, Path] = {}
    for key, kind, folder, discover in (
        ("agents", {"agent", "motif"}, "mn-motifs", discover_motifs),
        ("skills", {"skill"}, "mn-skills", lambda path: discover_projects(path, "skill")),
        ("blueprints", {"blueprint"}, "mn-blueprints", discover_blueprints),
    ):
        defaults = [root / folder] if root and (root / folder).is_dir() else []
        paths = configured(key, defaults)
        if len(paths) == 1:
            roots[key] = paths[0]
        if paths:
            for path in paths:
                entries.extend(discover(path))
        elif key not in config:
            entries.extend(Entry(**item) for item in snapshot["entries"] if item["kind"] in kind)
            notes.append(
                f"{key}: using the bundled versioned reference catalog; configure paths to discover current packages"
            )
    if sdk_root:
        entries.extend(discover_sdk(sdk_root))
    else:
        entries.extend(Entry(**item) for item in snapshot["entries"] if item["kind"] in SDK_KINDS)
        notes.append("SDK/blocks: using the bundled versioned reference catalog")
    for path in configured("blocks", []):
        entries.extend(block_entries(read_json(path, object_only=False), str(path)))
    seen = set()
    for entry in entries:
        key = (entry.kind, entry.id)
        if key in seen:
            raise SynapsyError(f"Duplicate catalog identity: {entry.kind} {entry.id}")
        seen.add(key)
    return Catalog(
        sorted(entries, key=lambda entry: (entry.kind, entry.id)),
        sdk_root,
        notes,
        roots.get("agents"),
        roots.get("skills"),
    )
