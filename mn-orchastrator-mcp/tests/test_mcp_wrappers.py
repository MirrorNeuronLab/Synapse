from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from mn_orchastrator_mcp import (
    analyze_problem_tool,
    compose_blueprint_tool,
    create_server,
    recommend_blueprint_tool,
    validate_blueprint_plan_tool,
)


WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


class McpWrapperTests(unittest.TestCase):
    def test_analyze_problem_tool_returns_dict(self) -> None:
        payload = analyze_problem_tool("Create a finance risk report blueprint.")

        self.assertEqual(payload["domain"], "finance")
        self.assertIn("title", payload)

    def test_compose_and_validate_tool_round_trip(self) -> None:
        plan = compose_blueprint_tool(
            "Create a sandboxed code review blueprint.",
            workspace_root=str(WORKSPACE_ROOT),
        )
        validation = validate_blueprint_plan_tool(plan, workspace_root=str(WORKSPACE_ROOT))

        self.assertIn("selected_agents", plan)
        self.assertTrue(validation["valid"], validation["errors"])

    def test_recommend_blueprint_tool_honors_limit(self) -> None:
        payload = recommend_blueprint_tool(
            "Build a science climate planning workflow.",
            limit=2,
            workspace_root=str(WORKSPACE_ROOT),
        )

        self.assertIn("references", payload)
        self.assertLessEqual(len(payload["references"]), 2)

    def test_codex_style_mcp_request_round_trip(self) -> None:
        plan = compose_blueprint_tool(
            (
                "OpenAI Codex needs a Synapse blueprint plan for a sandboxed code-generation "
                "and review workflow that validates Python output before handoff."
            ),
            workspace_root=str(WORKSPACE_ROOT),
        )
        selected_agents = {agent["template_id"] for agent in plan["selected_agents"]}
        selected_skills = {skill["skill_id"] for skill in plan["selected_skills"]}

        self.assertTrue(plan["validation"]["valid"], plan["validation"]["errors"])
        self.assertIn("mn-agents.data_sandboxed_codegen", selected_agents)
        self.assertIn("code_generation_skill", selected_skills)
        self.assertTrue(any("sandbox" in boundary.lower() for boundary in plan["boundaries"]))

    def test_create_server_reports_missing_optional_mcp_sdk(self) -> None:
        if importlib.util.find_spec("mcp") is not None:
            self.skipTest("MCP SDK is installed; missing-dependency behavior does not apply.")

        with self.assertRaisesRegex(RuntimeError, "optional MCP SDK"):
            create_server()


if __name__ == "__main__":
    unittest.main()
