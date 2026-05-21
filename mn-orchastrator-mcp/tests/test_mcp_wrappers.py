from __future__ import annotations

import importlib.util
import asyncio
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
        self.assertIn("code-generation-skill", selected_skills)
        self.assertTrue(any("sandbox" in boundary.lower() for boundary in plan["boundaries"]))

    def test_create_server_reports_missing_optional_mcp_sdk(self) -> None:
        if importlib.util.find_spec("mcp") is not None:
            self.skipTest("MCP SDK is installed; missing-dependency behavior does not apply.")

        with self.assertRaisesRegex(RuntimeError, "optional MCP SDK"):
            create_server()

    def test_fastmcp_server_exposes_expected_tool_names_when_sdk_installed(self) -> None:
        if importlib.util.find_spec("mcp") is None:
            self.skipTest("MCP SDK is not installed.")

        server = create_server()
        tools = asyncio.run(server.list_tools())
        names = {tool.name for tool in tools}

        self.assertIn("analyze_problem", names)
        self.assertIn("recommend_blueprint", names)
        self.assertIn("compose_blueprint", names)
        self.assertIn("validate_blueprint_plan", names)

    def test_stdio_mcp_server_round_trip_when_sdk_installed(self) -> None:
        if importlib.util.find_spec("mcp") is None:
            self.skipTest("MCP SDK is not installed.")
        server_command = WORKSPACE_ROOT / "Synapse" / ".venv" / "bin" / "mn-orchastrator-mcp"
        if not server_command.exists():
            self.skipTest("Installed mn-orchastrator-mcp console script is not available.")

        async def run_round_trip() -> tuple[set[str], dict[str, object]]:
            import json

            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(
                command=str(server_command),
                args=[],
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    result = await session.call_tool(
                        "compose_blueprint",
                        {
                            "problem": "Codex needs a sandboxed Python code generation and review blueprint.",
                            "workspace_root": str(WORKSPACE_ROOT),
                        },
                    )
                    text = getattr(result.content[0], "text", "")
                    return {tool.name for tool in tools.tools}, json.loads(text)

        tool_names, payload = asyncio.run(run_round_trip())
        selected_agents = {agent["template_id"] for agent in payload["selected_agents"]}  # type: ignore[index]

        self.assertIn("compose_blueprint", tool_names)
        self.assertTrue(payload["validation"]["valid"], payload["validation"]["errors"])  # type: ignore[index]
        self.assertIn("mn-agents.data_sandboxed_codegen", selected_agents)


if __name__ == "__main__":
    unittest.main()
