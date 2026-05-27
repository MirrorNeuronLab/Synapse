"""Catalog discovery for local MirrorNeuron repositories."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import AgentTemplate, BlueprintReference, SkillPackage
from .text import tokenize


@dataclass(frozen=True)
class CatalogPaths:
    """Filesystem locations for the three catalogs Synapse composes."""

    workspace_root: Path
    agents_dir: Path
    skills_dir: Path
    blueprints_dir: Path

    @classmethod
    def from_workspace(cls, workspace_root: str | Path) -> "CatalogPaths":
        root = Path(workspace_root).expanduser().resolve()
        return cls(
            workspace_root=root,
            agents_dir=root / "mn-agents",
            skills_dir=root / "mn-skills",
            blueprints_dir=root / "mn-blueprints",
        )


@dataclass(frozen=True)
class Catalog:
    """Discovered agents, skills, and blueprints."""

    paths: CatalogPaths
    agents: tuple[AgentTemplate, ...]
    skills: tuple[SkillPackage, ...]
    blueprints: tuple[BlueprintReference, ...]

    @property
    def agents_by_id(self) -> dict[str, AgentTemplate]:
        return {agent.template_id: agent for agent in self.agents}

    @property
    def skills_by_id(self) -> dict[str, SkillPackage]:
        skills: dict[str, SkillPackage] = {}
        for skill in self.skills:
            skills[skill.skill_id] = skill
            skills.setdefault(skill.skill_id.replace("-", "_"), skill)
        return skills

    @property
    def blueprints_by_id(self) -> dict[str, BlueprintReference]:
        return {blueprint.blueprint_id: blueprint for blueprint in self.blueprints}


def find_workspace_root(start: str | Path | None = None) -> Path:
    """Find the nearest workspace containing the MirrorNeuron catalogs."""

    candidates: list[Path] = []
    if start is not None:
        candidates.append(Path(start).expanduser().resolve())
    candidates.append(Path.cwd().resolve())
    candidates.extend(Path(__file__).resolve().parents)

    seen: set[Path] = set()
    for candidate in candidates:
        for path in (candidate, *candidate.parents):
            if path in seen:
                continue
            seen.add(path)
            if (
                (path / "mn-agents").is_dir()
                and (path / "mn-skills").is_dir()
                and (path / "mn-blueprints").is_dir()
            ):
                return path
    raise FileNotFoundError(
        "Could not find a workspace with mn-agents, mn-skills, and mn-blueprints. "
        "Pass workspace_root explicitly."
    )


def load_catalog(workspace_root: str | Path | None = None) -> Catalog:
    """Load all local catalogs from the MirrorNeuron workspace."""

    root = find_workspace_root(workspace_root)
    paths = CatalogPaths.from_workspace(root)
    return Catalog(
        paths=paths,
        agents=tuple(load_agent_templates(paths.agents_dir)),
        skills=tuple(load_skill_packages(paths.skills_dir)),
        blueprints=tuple(load_blueprint_references(paths.blueprints_dir)),
    )


def load_agent_templates(agents_dir: str | Path) -> list[AgentTemplate]:
    root = Path(agents_dir)
    agents: list[AgentTemplate] = []
    if not root.is_dir():
        return agents

    for agent_file in sorted(root.glob("*/agent.json")):
        data = _read_json(agent_file)
        if not data:
            continue
        template_id = str(data.get("template_id") or f"mn-agents.{agent_file.parent.name}")
        agents.append(
            AgentTemplate(
                template_id=template_id,
                version=str(data.get("version") or "0.0.0"),
                template_category=str(data.get("template_category") or ""),
                kind=str(data.get("kind") or ""),
                description=str(data.get("description") or ""),
                provides=tuple(str(item) for item in data.get("provides", [])),
                path=agent_file.parent,
            )
        )
    return agents


def load_skill_packages(skills_dir: str | Path) -> list[SkillPackage]:
    root = Path(skills_dir)
    skills: list[SkillPackage] = []
    if not root.is_dir():
        return skills

    for pyproject in sorted(root.glob("*/pyproject.toml")):
        data = _read_toml(pyproject)
        project = data.get("project", {}) if isinstance(data, dict) else {}
        package_name = str(project.get("name") or pyproject.parent.name)
        skills.append(
            SkillPackage(
                skill_id=_skill_id_from_package_name(package_name, pyproject.parent.name),
                package_name=package_name,
                description=str(project.get("description") or ""),
                path=pyproject.parent,
            )
        )
    return skills


def load_blueprint_references(blueprints_dir: str | Path) -> list[BlueprintReference]:
    root = Path(blueprints_dir)
    blueprints: list[BlueprintReference] = []
    if not root.is_dir():
        return blueprints

    for manifest_file in sorted(root.glob("*/manifest.json")):
        manifest = _read_json(manifest_file)
        if not manifest:
            continue
        metadata = manifest.get("metadata", {})
        blueprint_id = str(metadata.get("blueprint_id") or manifest_file.parent.name)
        category = str(metadata.get("category") or _category_from_id(blueprint_id))
        description = str(
            metadata.get("description")
            or manifest.get("description")
            or _read_first_paragraph(manifest_file.parent / "SPEC.md")
            or ""
        )
        used_agents = _extract_agent_uses(manifest)
        keywords = tuple(sorted(tokenize(" ".join([blueprint_id, category, description]))))
        blueprints.append(
            BlueprintReference(
                blueprint_id=blueprint_id,
                category=category,
                description=description,
                agent_templates=used_agents,
                keywords=keywords,
                path=manifest_file.parent,
            )
        )
    return blueprints


def _extract_agent_uses(manifest: dict[str, Any]) -> tuple[str, ...]:
    metadata = manifest.get("metadata", {})
    agent_templates = metadata.get("agent_templates", {})
    nodes = agent_templates.get("nodes", []) if isinstance(agent_templates, dict) else []
    uses: list[str] = []
    for node in nodes:
        if isinstance(node, dict) and node.get("uses"):
            uses.append(str(node["uses"]).split("@", 1)[0])
    return tuple(dict.fromkeys(uses))


def _category_from_id(blueprint_id: str) -> str:
    if "_" in blueprint_id:
        return blueprint_id.split("_", 1)[0]
    return "general"


def _skill_id_from_package_name(package_name: str, fallback: str) -> str:
    if package_name.startswith("mirrorneuron-"):
        return package_name.removeprefix("mirrorneuron-")
    if package_name:
        return package_name
    return fallback.replace("_", "-")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _read_first_paragraph(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = [line.strip("# ").strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else ""
