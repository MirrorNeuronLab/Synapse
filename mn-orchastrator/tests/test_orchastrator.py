from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from mn_orchastrator import (
    CompositionPlan,
    analyze_problem,
    compose_blueprint,
    load_catalog,
    plan_to_markdown,
    recommend_blueprints,
    validate_blueprint_plan,
)
from mn_orchastrator.cli import main as cli_main


WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


class OrchestratorTests(unittest.TestCase):
    def test_catalog_loads_expected_local_entries(self) -> None:
        catalog = load_catalog(WORKSPACE_ROOT)

        self.assertIn("mn-agents.data_python_executor", catalog.agents_by_id)
        self.assertIn("blueprint_support_skill", catalog.skills_by_id)
        self.assertIn("general_sandboxed_llm_codegen_review_loop", catalog.blueprints_by_id)

    def test_compose_code_problem_adds_sandbox_boundary(self) -> None:
        brief = analyze_problem(
            "Create a code generation blueprint that writes Python, reviews it, and validates it in a sandbox."
        )
        plan = compose_blueprint(brief, workspace_root=WORKSPACE_ROOT)
        validation = validate_blueprint_plan(plan, workspace_root=WORKSPACE_ROOT)

        selected_agents = {agent.template_id for agent in plan.selected_agents}
        self.assertIn("mn-agents.data_sandboxed_codegen", selected_agents)
        self.assertTrue(any("sandbox" in boundary.lower() for boundary in plan.boundaries))
        self.assertTrue(validation.valid, validation.errors)

    def test_compose_business_problem_recommends_reference(self) -> None:
        plan = compose_blueprint(
            "Build a business support triage workflow that ranks customer tickets and writes a report.",
            workspace_root=WORKSPACE_ROOT,
        )
        validation = validate_blueprint_plan(plan, workspace_root=WORKSPACE_ROOT)

        self.assertEqual(plan.category, "business")
        self.assertGreaterEqual(len(plan.reference_blueprints), 1)
        self.assertGreaterEqual(len(plan.workflow_stages), 1)
        self.assertTrue(validation.valid, validation.errors)

    def test_plan_round_trips_through_dict_and_markdown(self) -> None:
        plan = compose_blueprint(
            "Create a finance portfolio risk report workflow.",
            workspace_root=WORKSPACE_ROOT,
        )

        restored = CompositionPlan.from_dict(plan.to_dict())
        validation = validate_blueprint_plan(restored, workspace_root=WORKSPACE_ROOT)
        markdown = plan_to_markdown(restored, validation)

        self.assertEqual(restored.blueprint_id, plan.blueprint_id)
        self.assertIn("## Selected Agents", markdown)
        self.assertIn("Status: `valid`", markdown)

    def test_recommendations_honor_limit(self) -> None:
        brief = analyze_problem("Build a science experiment selection workflow.")
        recommendations = recommend_blueprints(brief, limit=2, workspace_root=WORKSPACE_ROOT)

        self.assertLessEqual(len(recommendations), 2)
        self.assertGreaterEqual(len(recommendations), 1)

    def test_validation_rejects_unknown_references(self) -> None:
        plan = compose_blueprint(
            "Build a business report workflow.",
            workspace_root=WORKSPACE_ROOT,
        ).to_dict()
        plan["selected_agents"].append({"template_id": "mn-agents.missing", "reason": "test"})
        plan["selected_skills"].append({"skill_id": "missing_skill", "package_name": "missing", "reason": "test"})
        plan["reference_blueprints"].append("missing_blueprint")

        validation = validate_blueprint_plan(plan, workspace_root=WORKSPACE_ROOT)

        self.assertFalse(validation.valid)
        self.assertIn("Unknown agent template: mn-agents.missing", validation.errors)
        self.assertIn("Unknown skill package: missing_skill", validation.errors)
        self.assertIn("Unknown reference blueprint: missing_blueprint", validation.errors)

    def test_validation_requires_named_llm_config_surface(self) -> None:
        plan = compose_blueprint(
            "Build a business support triage workflow that recommends actions.",
            workspace_root=WORKSPACE_ROOT,
        ).to_dict()
        plan["config_surface"] = [
            item for item in plan["config_surface"] if item != "llm_config"
        ]

        validation = validate_blueprint_plan(plan, workspace_root=WORKSPACE_ROOT)

        self.assertFalse(validation.valid)
        self.assertIn("LLM-capable agents must expose llm_config in the config surface.", validation.errors)

    def test_cli_compose_json_accepts_workspace_after_subcommand(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli_main(
                [
                    "compose",
                    "Build a business support triage workflow that ranks tickets.",
                    "--workspace-root",
                    str(WORKSPACE_ROOT),
                    "--format",
                    "json",
                ]
            )

        payload = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(payload["category"], "business")
        self.assertTrue(payload["validation"]["valid"], payload["validation"]["errors"])

    def test_cli_compose_json_accepts_workspace_before_subcommand(self) -> None:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli_main(
                [
                    "--workspace-root",
                    str(WORKSPACE_ROOT),
                    "compose",
                    "Create a sandboxed code review blueprint.",
                    "--format",
                    "json",
                ]
            )

        payload = json.loads(stdout.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertTrue(payload["validation"]["valid"], payload["validation"]["errors"])

    def test_catalog_loads_minimal_temp_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            agent_dir = root / "mn-agents" / "data_test_agent"
            skill_dir = root / "mn-skills" / "test_skill"
            blueprint_dir = root / "mn-blueprints" / "general_test_blueprint"
            agent_dir.mkdir(parents=True)
            skill_dir.mkdir(parents=True)
            blueprint_dir.mkdir(parents=True)
            (agent_dir / "agent.json").write_text(
                json.dumps(
                    {
                        "template_id": "mn-agents.data_test_agent",
                        "version": "1.0.0",
                        "template_category": "data",
                        "kind": "executor",
                        "description": "Test agent.",
                        "provides": ["test"],
                    }
                ),
                encoding="utf-8",
            )
            (skill_dir / "pyproject.toml").write_text(
                "\n".join(
                    [
                        "[project]",
                        'name = "mirrorneuron-test-skill"',
                        'description = "Test skill."',
                    ]
                ),
                encoding="utf-8",
            )
            (blueprint_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "description": "Test blueprint.",
                        "metadata": {
                            "blueprint_id": "general_test_blueprint",
                            "category": "general",
                            "description": "Test blueprint.",
                            "agent_templates": {
                                "nodes": [
                                    {
                                        "node_id": "test",
                                        "uses": "mn-agents.data_test_agent@1.0.0",
                                    }
                                ]
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )

            catalog = load_catalog(root)

        self.assertIn("mn-agents.data_test_agent", catalog.agents_by_id)
        self.assertIn("test_skill", catalog.skills_by_id)
        self.assertIn("general_test_blueprint", catalog.blueprints_by_id)


if __name__ == "__main__":
    unittest.main()
