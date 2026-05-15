"""Synapse orchestrator package."""

from .catalog import Catalog, CatalogPaths, load_catalog
from .compose import analyze_problem, compose_blueprint, recommend_blueprints
from .models import (
    AgentSelection,
    AgentTemplate,
    BlueprintReference,
    CompositionPlan,
    ProblemBrief,
    SkillPackage,
    SkillSelection,
    ValidationResult,
    WorkflowStage,
)
from .render import plan_to_markdown
from .scaffold import scaffold_blueprint
from .validate import validate_blueprint_plan

__all__ = [
    "AgentSelection",
    "AgentTemplate",
    "BlueprintReference",
    "Catalog",
    "CatalogPaths",
    "CompositionPlan",
    "ProblemBrief",
    "SkillPackage",
    "SkillSelection",
    "ValidationResult",
    "WorkflowStage",
    "analyze_problem",
    "compose_blueprint",
    "load_catalog",
    "plan_to_markdown",
    "scaffold_blueprint",
    "recommend_blueprints",
    "validate_blueprint_plan",
]
