# Synapse Specification

Synapse is the blueprint-construction layer for MirrorNeuron.

It is a Python system that studies a special problem, selects reusable pieces from `mn-agents` and `mn-skills`, compares the request against existing `mn-blueprints`, and produces a concrete blueprint composition plan. Over time, Synapse should be able to scaffold a deployable blueprint folder, but this first specification defines the documentation and architecture target only.

Synapse can be understood as self-organizing software: it does not solve every problem with one fixed workflow. Instead, it reassembles existing modules into a new workflow shape based on the problem, constraints, and reference blueprints already present in the repository.

The concept is intentionally similar to playing LEGO: `mn-agents` are reusable working bricks, `mn-skills` are capability bricks, and `mn-blueprints` are reference builds. Synapse studies the problem, chooses the right bricks, reuses proven build patterns when possible, and assembles a new blueprint plan.

## Purpose

MirrorNeuron already has three reusable libraries:

- `mn-agents`: versioned agent templates for workflow nodes.
- `mn-skills`: installable Python helper packages for reusable capabilities.
- `mn-blueprints`: deployable workflow blueprints that combine agents, skills, payloads, configuration, tests, and documentation.

Synapse decides how those pieces should be combined for a new problem.

The first implementation target is not autonomous execution. The first target is reliable composition: given a structured problem brief, Synapse should recommend a blueprint shape, explain the selected agents and skills, cite similar reference blueprints, and produce a validation-ready plan.

## Architecture

Synapse has two Python components:

1. `orchestrator`
2. `mcp-server`

### Orchestrator

The orchestrator is the core planner. It accepts a problem brief and returns a blueprint composition proposal.

Responsibilities:

- Normalize a user problem into a structured brief.
- Search existing `mn-blueprints` for similar workflow patterns.
- Inspect `mn-agents` for reusable control and data agent templates.
- Inspect `mn-skills` for reusable helper packages.
- Select a small set of agents and skills that fit the problem.
- Propose workflow topology, message flow, artifacts, config, and validation checks.
- Prefer adapting existing blueprint patterns before inventing a new orchestration shape.
- Produce a human-readable blueprint plan first.
- Later, scaffold a `mn-blueprints/<blueprint_id>` folder from the accepted plan.

The orchestrator does not replace MirrorNeuron runtime execution. MirrorNeuron remains responsible for scheduling agents, routing messages, tracking run state, writing artifacts, and enforcing runtime boundaries.

### MCP Server

The MCP server exposes Synapse to external coding agents and local developer tools.

Target consumers include:

- OpenAI Codex
- Anthropic Claude Code
- other MCP-capable developer agents

Responsibilities:

- Provide tool-style access to Synapse planning operations.
- Accept structured problem briefs from coding agents.
- Return composition plans with selected agents, skills, reference blueprints, and validation notes.
- Keep generated output inspectable before files are written.
- Support future scaffold generation only after the caller explicitly requests it.

The MCP server should not embed provider-specific assumptions into the core orchestrator. Provider adapters can live at the boundary, while the orchestration model remains generic Python.

## Core Concepts

### Problem Brief

A problem brief is the normalized input to Synapse.

It should capture:

- problem title and domain
- user goal
- expected inputs
- expected outputs
- audience or operator
- constraints
- external systems or providers
- safety, approval, or sandbox needs
- success criteria
- prototype limits

The problem brief should be explicit enough that Synapse can choose reusable modules without guessing hidden domain requirements.

### Agent Catalog

The agent catalog is discovered from `mn-agents`.

Synapse should treat these entries as reusable workflow templates, not final runtime nodes. A selected agent must be actualized by a blueprint using `uses`, `with`, and `config`.

Control agents should be used for lifecycle, routing, retry, joins, filters, checkpoints, approvals, inputs, outputs, and service control.

Data agents should be used for Python execution, native modules, LLM decisions, LLM tool use, observation, sandboxed code work, edge model inference, and data services.

### Skill Catalog

The skill catalog is discovered from `mn-skills`.

Synapse should treat skills as reusable Python packages that add focused capability to blueprint payloads. Skills should stay generic. Domain-specific policy, prompts, scenario data, and customer assumptions belong in the generated blueprint, not in the skill library.

### Blueprint Reference Set

The blueprint reference set is discovered from `mn-blueprints`.

Synapse should use existing blueprints as architectural examples. A reference blueprint can inform:

- workflow topology
- manifest structure
- message names
- artifact layout
- config conventions
- testing patterns
- README and SPEC structure

Synapse should prefer a close reference blueprint when one exists. New orchestration shapes should be introduced only when existing patterns do not fit the problem.

### Composition Plan

A composition plan is the main first-step output from Synapse.

It should include:

- proposed blueprint id and category
- short problem summary
- reference blueprints used
- selected agent templates
- selected skills
- workflow stages
- message flow
- expected artifacts
- config surface
- sandbox, approval, or provider boundaries
- test and validation plan

The composition plan should be human-readable and suitable for review before any scaffold is generated.

### Validation Pass

Synapse should validate a composition plan before generating code or files.

Validation should check:

- every selected agent exists in `mn-agents`
- every selected skill exists in `mn-skills`
- reference blueprints exist in `mn-blueprints`
- LLM-capable agents reference named config instead of hardcoded model settings
- code-generation, shell-driving, browser-driving, or untrusted-input agents declare a sandbox boundary
- domain logic is assigned to the generated blueprint, not to shared agents or skills
- required messages and artifacts are named clearly enough for tests
- the plan can be explained without relying on hidden provider credentials

### Generated Blueprint

A generated blueprint is a future output, not part of this first documentation step.

When implemented, scaffold generation should create a deployable folder under `mn-blueprints/<blueprint_id>` with the usual MirrorNeuron blueprint files:

- `manifest.json`
- `config/default.json`
- `README.md`
- `SPEC.md`
- `payloads/`
- `tests/`

Scaffolding should preserve provenance: which agents, skills, and reference blueprints informed the generated workflow.

## Future Interfaces

No code API is implemented in this step. These are target interfaces for later work.

### Python Orchestrator API

Target shape:

```python
from synapse.orchestrator import ProblemBrief, compose_blueprint

brief = ProblemBrief(
    title="Customer support escalation triage",
    domain="business",
    goal="Route incoming support cases and recommend escalation actions.",
)

plan = compose_blueprint(brief)
```

The API should return a structured composition proposal that can be rendered as Markdown, JSON, or a scaffold request.

### MCP Tools

Target MCP operations:

- `analyze_problem`: normalize a natural-language request into a problem brief.
- `recommend_blueprint`: find relevant existing blueprint patterns.
- `compose_blueprint`: select agents and skills and produce a composition plan.
- `validate_blueprint_plan`: verify that the plan references valid modules and follows MirrorNeuron boundaries.

### Generated Outputs

Initial outputs should be review artifacts:

- Markdown composition plan
- JSON composition plan
- validation report

Later outputs can include:

- scaffolded `mn-blueprints/<blueprint_id>` folder
- generated manifest draft
- generated config draft
- generated README and SPEC draft
- test fixtures for the proposed workflow

## Boundaries

Synapse owns blueprint composition decisions.

Synapse does not own:

- runtime scheduling
- run-store persistence
- workflow execution
- shared agent-template behavior
- reusable skill package behavior
- provider credentials
- customer-specific secrets

`mn-agents` remains the reusable agent-template library.

`mn-skills` remains the reusable helper-package library.

`mn-blueprints` remains the deployable workflow catalog.

Synapse is the planner that chooses how those libraries should be assembled for a given special problem.

## Implementation Principles

- Start with documentation and plan generation before scaffold generation.
- Prefer explicit structured inputs and outputs over free-form hidden state.
- Prefer existing blueprint patterns before inventing new ones.
- Keep provider-specific integrations at the MCP or adapter boundary.
- Keep domain-specific prompts, policy, scenario data, and final artifact meaning inside generated blueprints.
- Keep shared agents and skills reusable, versioned, and testable.
- Make every generated decision explainable through references to agents, skills, blueprints, or user constraints.
- Never store credentials, tokens, cookies, private keys, or customer secrets in Synapse docs, defaults, fixtures, or generated blueprints.

## First Milestone

The first milestone is complete when:

- `SPEC.md` defines the Synapse architecture and future interfaces.
- `AGENTS.md` guides future coding agents working in the Synapse folder.
- The documents align with existing MirrorNeuron vocabulary.
- The documents clearly state that no Python implementation exists yet.
