"""MCP server wrapper for mn-orchastrator."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mn_orchastrator import (
    CompositionPlan,
    ProblemBrief,
    analyze_problem,
    compose_blueprint,
    recommend_blueprints,
    validate_blueprint_plan,
)


def analyze_problem_tool(request: str) -> dict[str, Any]:
    """Normalize a natural-language request into a problem brief."""

    return analyze_problem(request).to_dict()


def recommend_blueprint_tool(
    problem: str | dict[str, Any],
    *,
    limit: int = 3,
    workspace_root: str | None = None,
) -> dict[str, Any]:
    """Return relevant reference blueprints for a problem."""

    brief = _coerce_problem(problem)
    references = recommend_blueprints(
        brief,
        limit=limit,
        workspace_root=Path(workspace_root).expanduser() if workspace_root else None,
    )
    return {"references": [reference.to_dict() for reference in references]}


def compose_blueprint_tool(
    problem: str | dict[str, Any],
    *,
    workspace_root: str | None = None,
) -> dict[str, Any]:
    """Compose a blueprint plan from a problem brief."""

    brief = _coerce_problem(problem)
    plan = compose_blueprint(
        brief,
        workspace_root=Path(workspace_root).expanduser() if workspace_root else None,
    )
    validation = validate_blueprint_plan(
        plan,
        workspace_root=Path(workspace_root).expanduser() if workspace_root else None,
    )
    payload = plan.to_dict()
    payload["validation"] = validation.to_dict()
    return payload


def validate_blueprint_plan_tool(
    plan: dict[str, Any],
    *,
    workspace_root: str | None = None,
) -> dict[str, Any]:
    """Validate a previously composed blueprint plan."""

    result = validate_blueprint_plan(
        CompositionPlan.from_dict(plan),
        workspace_root=Path(workspace_root).expanduser() if workspace_root else None,
    )
    return result.to_dict()


def create_server() -> Any:
    """Create a FastMCP server when the optional MCP SDK is installed."""

    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "The optional MCP SDK is not installed. Install mn-orchastrator-mcp with the [mcp] extra."
        ) from exc

    mcp = FastMCP("mn-orchastrator")

    @mcp.tool(name="analyze_problem")
    def analyze_problem_mcp(request: str) -> dict[str, Any]:
        return analyze_problem_tool(request)

    @mcp.tool(name="recommend_blueprint")
    def recommend_blueprint_mcp(
        problem: str,
        limit: int = 3,
        workspace_root: str | None = None,
    ) -> dict[str, Any]:
        return recommend_blueprint_tool(problem, limit=limit, workspace_root=workspace_root)

    @mcp.tool(name="compose_blueprint")
    def compose_blueprint_mcp(problem: str, workspace_root: str | None = None) -> dict[str, Any]:
        return compose_blueprint_tool(problem, workspace_root=workspace_root)

    @mcp.tool(name="validate_blueprint_plan")
    def validate_blueprint_plan_mcp(plan: dict[str, Any], workspace_root: str | None = None) -> dict[str, Any]:
        return validate_blueprint_plan_tool(plan, workspace_root=workspace_root)

    return mcp


def main() -> int:
    server = create_server()
    server.run()
    return 0


def _coerce_problem(problem: str | dict[str, Any]) -> ProblemBrief:
    if isinstance(problem, str):
        return analyze_problem(problem)
    return ProblemBrief.from_dict(problem)


if __name__ == "__main__":
    raise SystemExit(main())
