"""Validation for Synapse composition plans."""

from __future__ import annotations

from pathlib import Path

from .catalog import Catalog, load_catalog
from .models import CompositionPlan, ValidationResult


def validate_blueprint_plan(
    plan: CompositionPlan | dict[str, object],
    *,
    workspace_root: str | Path | None = None,
    catalog: Catalog | None = None,
) -> ValidationResult:
    """Validate that a composition plan references known local modules."""

    normalized = plan if isinstance(plan, CompositionPlan) else CompositionPlan.from_dict(plan)
    loaded = catalog or load_catalog(workspace_root)
    agent_ids = set(loaded.agents_by_id)
    skill_ids = set(loaded.skills_by_id)
    blueprint_ids = set(loaded.blueprints_by_id)
    errors: list[str] = []
    warnings: list[str] = []

    for selection in normalized.selected_agents:
        if selection.template_id not in agent_ids:
            errors.append(f"Unknown agent template: {selection.template_id}")

    for selection in normalized.selected_skills:
        if selection.skill_id not in skill_ids:
            errors.append(f"Unknown skill package: {selection.skill_id}")

    for blueprint_id in normalized.reference_blueprints:
        if blueprint_id not in blueprint_ids:
            errors.append(f"Unknown reference blueprint: {blueprint_id}")

    selected_agent_ids = {selection.template_id for selection in normalized.selected_agents}
    if any(agent_id.startswith("mn-agents.data_llm") for agent_id in selected_agent_ids):
        if "llm_config" not in normalized.config_surface:
            errors.append("LLM-capable agents must expose llm_config in the config surface.")

    needs_sandbox = (
        "mn-agents.data_sandboxed_codegen" in selected_agent_ids
        or any("code" in artifact for artifact in normalized.expected_artifacts)
    )
    if needs_sandbox and not any("sandbox" in boundary.lower() for boundary in normalized.boundaries):
        errors.append("Plans involving code or scaffold generation must declare a sandbox boundary.")

    if not normalized.reference_blueprints:
        warnings.append("No reference blueprints were selected; review whether a new workflow shape is justified.")

    if len(normalized.selected_agents) < 2:
        warnings.append("The plan selects very few agents; confirm this is enough for a blueprint workflow.")

    if not normalized.selected_skills:
        warnings.append("The plan selects no skills; confirm no reusable helper package applies.")

    if not normalized.workflow_stages:
        errors.append("The plan must include at least one workflow stage.")

    return ValidationResult(valid=not errors, errors=tuple(errors), warnings=tuple(warnings))
