"""Typed data models for Synapse composition."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


def _tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


@dataclass(frozen=True)
class ProblemBrief:
    title: str
    goal: str
    domain: str = "general"
    raw_request: str = ""
    expected_inputs: tuple[str, ...] = ()
    expected_outputs: tuple[str, ...] = ()
    audience: str = ""
    constraints: tuple[str, ...] = ()
    external_systems: tuple[str, ...] = ()
    safety_needs: tuple[str, ...] = ()
    success_criteria: tuple[str, ...] = ()
    prototype_limits: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "ProblemBrief":
        return cls(
            title=str(data.get("title") or "Untitled problem"),
            goal=str(data.get("goal") or data.get("raw_request") or ""),
            domain=str(data.get("domain") or "general"),
            raw_request=str(data.get("raw_request") or ""),
            expected_inputs=_tuple(data.get("expected_inputs")),
            expected_outputs=_tuple(data.get("expected_outputs")),
            audience=str(data.get("audience") or ""),
            constraints=_tuple(data.get("constraints")),
            external_systems=_tuple(data.get("external_systems")),
            safety_needs=_tuple(data.get("safety_needs")),
            success_criteria=_tuple(data.get("success_criteria")),
            prototype_limits=_tuple(data.get("prototype_limits")),
        )

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class AgentTemplate:
    template_id: str
    version: str
    template_category: str
    kind: str
    description: str
    provides: tuple[str, ...]
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class SkillPackage:
    skill_id: str
    package_name: str
    description: str
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class BlueprintReference:
    blueprint_id: str
    category: str
    description: str
    agent_templates: tuple[str, ...]
    keywords: tuple[str, ...]
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class AgentSelection:
    template_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class SkillSelection:
    skill_id: str
    package_name: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class WorkflowStage:
    name: str
    agent_template: str
    skills: tuple[str, ...]
    description: str
    emits: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class CompositionPlan:
    blueprint_id: str
    category: str
    title: str
    problem_summary: str
    reference_blueprints: tuple[str, ...]
    selected_agents: tuple[AgentSelection, ...]
    selected_skills: tuple[SkillSelection, ...]
    workflow_stages: tuple[WorkflowStage, ...]
    message_flow: tuple[str, ...]
    expected_artifacts: tuple[str, ...]
    config_surface: tuple[str, ...]
    boundaries: tuple[str, ...]
    validation_notes: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "CompositionPlan":
        return cls(
            blueprint_id=str(data.get("blueprint_id") or ""),
            category=str(data.get("category") or "general"),
            title=str(data.get("title") or ""),
            problem_summary=str(data.get("problem_summary") or ""),
            reference_blueprints=_tuple(data.get("reference_blueprints")),
            selected_agents=tuple(
                AgentSelection(template_id=str(item.get("template_id")), reason=str(item.get("reason") or ""))
                for item in data.get("selected_agents", [])  # type: ignore[union-attr]
                if isinstance(item, dict)
            ),
            selected_skills=tuple(
                SkillSelection(
                    skill_id=str(item.get("skill_id")),
                    package_name=str(item.get("package_name") or ""),
                    reason=str(item.get("reason") or ""),
                )
                for item in data.get("selected_skills", [])  # type: ignore[union-attr]
                if isinstance(item, dict)
            ),
            workflow_stages=tuple(
                WorkflowStage(
                    name=str(item.get("name")),
                    agent_template=str(item.get("agent_template")),
                    skills=_tuple(item.get("skills")),
                    description=str(item.get("description") or ""),
                    emits=_tuple(item.get("emits")),
                )
                for item in data.get("workflow_stages", [])  # type: ignore[union-attr]
                if isinstance(item, dict)
            ),
            message_flow=_tuple(data.get("message_flow")),
            expected_artifacts=_tuple(data.get("expected_artifacts")),
            config_surface=_tuple(data.get("config_surface")),
            boundaries=_tuple(data.get("boundaries")),
            validation_notes=_tuple(data.get("validation_notes")),
        )

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return _asdict(self)


def _asdict(value: object) -> dict[str, Any]:
    def convert(item: Any) -> Any:
        if isinstance(item, Path):
            return str(item)
        if isinstance(item, tuple):
            return [convert(child) for child in item]
        if isinstance(item, list):
            return [convert(child) for child in item]
        if isinstance(item, dict):
            return {key: convert(child) for key, child in item.items()}
        return item

    return convert(asdict(value))
