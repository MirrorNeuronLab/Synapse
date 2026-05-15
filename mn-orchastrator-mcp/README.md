# mn-orchastrator-mcp

MCP-facing package for Synapse.

This package wraps `mn-orchastrator` operations as MCP tools for coding agents such as OpenAI Codex and Anthropic Claude Code.

The distribution name intentionally follows the requested spelling: `mn-orchastrator-mcp`. Import it as `mn_orchastrator_mcp`.

## Tools

- `analyze_problem`
- `recommend_blueprint`
- `compose_blueprint`
- `validate_blueprint_plan`

## Running

Install with the optional MCP dependency when you want to run a server:

```bash
pip install ".[mcp]"
mn-orchastrator-mcp
```

The wrapper functions can be used in tests without the MCP SDK installed.
