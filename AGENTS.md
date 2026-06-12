# AGENTS.md

Guidance for future AI coding agents working in `Synapse`.

## Project Shape

Synapse is a new Python component for composing MirrorNeuron blueprints.

It should become a planning and scaffold-generation layer that combines:

- agent templates from `../mn-agents`
- reusable skill packages from `../mn-skills`
- reference workflow patterns from `../mn-blueprints`

The current first step is documentation only. Do not assume a Python package, CLI, MCP server, or generated blueprint scaffold already exists unless those files are present in the repo.

## Issue Fixing Policy

- Unless the user explicitly asks for a temporary workaround, fix the root cause in the intended layer or contract.
- Avoid adding fallback paths, compatibility shims, feature flags, or temp solutions that mask a broken primary path.
- If fallback behavior is already product-specified, keep it narrow, documented, and tested; do not use it to avoid fixing the primary path.


## Product Intent

Treat Synapse as self-organizing blueprint construction software.

Given a special problem, Synapse should:

1. understand the problem brief
2. look for similar existing blueprints
3. choose reusable agents and skills
4. propose a workflow topology
5. validate the proposed composition
6. later scaffold a deployable blueprint only after the plan is accepted

The key behavior is recomposition. Synapse should reassemble existing modules to solve different problems rather than hardcoding one fixed workflow.

## Repository Boundaries

Respect the existing MirrorNeuron separation of responsibilities:

- `mn-agents` owns reusable agent templates.
- `mn-skills` owns reusable Python helper packages.
- `mn-blueprints` owns deployable workflow blueprints.
- `Synapse` owns planning, recommendation, validation, and future scaffolding.

Do not move domain logic into shared agents or skills just because Synapse needs it. Domain prompts, policy choices, scenario data, customer assumptions, and final artifact semantics belong in the generated blueprint.

Do not make Synapse a runtime scheduler. MirrorNeuron remains responsible for executing workflows.

## Implementation Guidance

When implementation begins, keep the first version small and inspectable.

Recommended structure:

```text
Synapse/
  SPEC.md
  AGENTS.md
  README.md
  pyproject.toml
  synapse/
    orchestrator/
      __init__.py
      brief.py
      catalog.py
      compose.py
      validate.py
    mcp_server/
      __init__.py
      server.py
  tests/
```

Start with deterministic catalog reading and plan generation before adding LLM behavior. A useful first orchestrator can inspect local files, rank reference blueprints with simple metadata, and emit a clear composition plan without calling an external model.

If LLM support is added later, it should be optional and configured through named environment variables or explicit runtime config. Tests should not require live provider access.

## MCP Server Guidance

The MCP server should expose Synapse capabilities to coding agents such as OpenAI Codex and Anthropic Claude Code.

Target tool boundaries:

- `analyze_problem`: turn a request into a structured problem brief.
- `recommend_blueprint`: identify relevant reference blueprints.
- `compose_blueprint`: propose selected agents, skills, workflow stages, and artifacts.
- `validate_blueprint_plan`: check references and safety boundaries.

Keep MCP tools narrow and auditable. They should return structured data plus human-readable explanations. File creation should be a separate explicit action, not a side effect of analysis.

## Coding Rules

- Prefer typed Python models for problem briefs, catalog entries, and composition plans.
- Prefer structured parsing of JSON and Markdown front matter over ad hoc string slicing.
- Keep generated decisions explainable with references to existing agents, skills, blueprints, or user constraints.
- Keep provider adapters separate from orchestration logic.
- Do not hardcode OpenAI, Anthropic, or any other provider into the core planner.
- Do not store credentials, tokens, cookies, private keys, or customer secrets in this repository.
- Do not claim a blueprint scaffold is runnable until tests or smoke checks prove it.

## Testing Guidance

Favor deterministic tests that work offline.

Useful tests for the first implementation:

- catalog discovery finds expected entries in `mn-agents`, `mn-skills`, and `mn-blueprints`
- missing catalog paths produce clear validation errors
- a simple problem brief produces a composition plan with at least one reference blueprint
- selected agents and skills must exist before validation passes
- code-generation or shell-driving plans require an explicit sandbox note
- LLM-capable plans use named config and do not hardcode provider credentials

Provider-backed tests should be optional smoke tests only.

## Documentation Guidance

Keep `SPEC.md` aligned with implementation. If the Python API, MCP tools, or scaffold shape changes, update the spec in the same change.

When adding examples, make clear whether they are:

- implemented behavior
- target behavior
- illustrative pseudo-code

Avoid implying that Synapse can already generate or run blueprints until the implementation exists.
