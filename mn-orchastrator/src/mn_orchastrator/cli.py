"""Command line interface for mn-orchastrator."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .compose import analyze_problem, compose_blueprint, recommend_blueprints
from .render import plan_to_markdown
from .scaffold import scaffold_blueprint
from .validate import validate_blueprint_plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mn-orchastrator")
    parser.add_argument(
        "--workspace-root",
        dest="workspace_root",
        default=None,
        help="Path containing mn-agents, mn-skills, and mn-blueprints.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    analyze_parser = subparsers.add_parser("analyze", help="Analyze a problem request.")
    analyze_parser.add_argument("request")
    _add_workspace_arg(analyze_parser)

    recommend_parser = subparsers.add_parser("recommend", help="Recommend reference blueprints.")
    recommend_parser.add_argument("request")
    recommend_parser.add_argument("--limit", type=int, default=3)
    _add_workspace_arg(recommend_parser)

    compose_parser = subparsers.add_parser("compose", help="Compose a blueprint plan.")
    compose_parser.add_argument("request")
    compose_parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    _add_workspace_arg(compose_parser)

    scaffold_parser = subparsers.add_parser("scaffold", help="Create a blueprint folder from a composed plan.")
    scaffold_parser.add_argument("request")
    scaffold_parser.add_argument(
        "--output-root",
        default=None,
        help="Directory where the blueprint folder should be created. Defaults to <workspace-root>/mn-blueprints.",
    )
    scaffold_parser.add_argument("--overwrite", action="store_true", help="Overwrite existing scaffolded files.")
    _add_workspace_arg(scaffold_parser)

    args = parser.parse_args(argv)
    workspace_root = Path(args.workspace_root).expanduser() if args.workspace_root else None

    if args.command == "analyze":
        brief = analyze_problem(args.request)
        print(json.dumps(brief.to_dict(), indent=2, sort_keys=True))
        return 0

    if args.command == "recommend":
        brief = analyze_problem(args.request)
        recommendations = recommend_blueprints(brief, limit=args.limit, workspace_root=workspace_root)
        print(json.dumps([item.to_dict() for item in recommendations], indent=2, sort_keys=True))
        return 0

    if args.command == "compose":
        brief = analyze_problem(args.request)
        plan = compose_blueprint(brief, workspace_root=workspace_root)
        validation = validate_blueprint_plan(plan, workspace_root=workspace_root)
        if args.format == "json":
            payload = plan.to_dict()
            payload["validation"] = validation.to_dict()
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(plan_to_markdown(plan, validation))
        return 0

    if args.command == "scaffold":
        brief = analyze_problem(args.request)
        plan = compose_blueprint(brief, workspace_root=workspace_root)
        output_root = Path(args.output_root).expanduser() if args.output_root else None
        result = scaffold_blueprint(
            plan,
            workspace_root=workspace_root,
            output_root=output_root,
            overwrite=args.overwrite,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    return 2


def _add_workspace_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace-root",
        dest="workspace_root",
        default=argparse.SUPPRESS,
        help="Path containing mn-agents, mn-skills, and mn-blueprints.",
    )


if __name__ == "__main__":
    raise SystemExit(main())
