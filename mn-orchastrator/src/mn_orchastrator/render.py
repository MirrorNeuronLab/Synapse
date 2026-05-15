"""Render composition plans for human review."""

from __future__ import annotations

from .models import CompositionPlan, ValidationResult


def plan_to_markdown(plan: CompositionPlan, validation: ValidationResult | None = None) -> str:
    """Render a composition plan as compact Markdown."""

    lines = [
        f"# {plan.title}",
        "",
        f"Blueprint id: `{plan.blueprint_id}`",
        f"Category: `{plan.category}`",
        "",
        "## Summary",
        "",
        plan.problem_summary,
        "",
        "## Reference Blueprints",
        "",
    ]
    lines.extend(_bullets(plan.reference_blueprints, fallback="No close reference blueprint found."))
    lines.extend(["", "## Selected Agents", ""])
    lines.extend(
        f"- `{agent.template_id}`: {agent.reason}"
        for agent in plan.selected_agents
    )
    lines.extend(["", "## Selected Skills", ""])
    lines.extend(
        f"- `{skill.skill_id}` (`{skill.package_name}`): {skill.reason}"
        for skill in plan.selected_skills
    )
    lines.extend(["", "## Workflow Stages", ""])
    lines.extend(
        f"- `{stage.name}` uses `{stage.agent_template}` and emits {', '.join(stage.emits)}."
        for stage in plan.workflow_stages
    )
    lines.extend(["", "## Message Flow", ""])
    lines.extend(_bullets(plan.message_flow))
    lines.extend(["", "## Boundaries", ""])
    lines.extend(_bullets(plan.boundaries))
    lines.extend(["", "## Expected Artifacts", ""])
    lines.extend(_bullets(plan.expected_artifacts))
    if validation is not None:
        lines.extend(["", "## Validation", ""])
        status = "valid" if validation.valid else "invalid"
        lines.append(f"Status: `{status}`")
        if validation.errors:
            lines.extend(["", "Errors:"])
            lines.extend(_bullets(validation.errors))
        if validation.warnings:
            lines.extend(["", "Warnings:"])
            lines.extend(_bullets(validation.warnings))
    return "\n".join(lines).rstrip() + "\n"


def _bullets(items: tuple[str, ...], fallback: str = "None.") -> list[str]:
    if not items:
        return [f"- {fallback}"]
    return [f"- {item}" for item in items]
