# AGENTS.md

These instructions apply only to `Synapse`.

## Project Shape

Synapse contains the standalone `synapsy` pip distribution and CLI in
`src/synapsy/`, with tests in `tests/`. `README.md` and `SPEC.md` describe the
implemented interfaces: `synapsy create`, `synapsy update`, `synapsy agent`, `synapsy verify`,
`synapsy catalog` and `synapsy setup`. `INSTALL.md` is the page a user's agent follows.
The runtime runs `synapsy.extension` for `mn synapse` and the API; `SKILL.md` teaches those
commands only.
Typer and Rich provide the command-line interface. There is no MCP server.

Catalog discovery combines:

- agent templates, workflow motifs and handler motifs from `../mn-motifs/index.json`
- reusable skill packages from `../mn-skills`
- reference blueprints from `../mn-blueprints` (or a configured path; bundled with
  role documents for standalone use via `sync_contracts.py --blueprints`)
- blocks, components, schemas, and authoring contracts from `../mn-sdk/python`

Versioned references in `src/synapsy/data/` support standalone use. Refresh them
explicitly with `scripts/sync_contracts.py`, preserving provenance and tests.
Package versions come from the release list in `../mn-deploy`, never from Git tags or
unreleased source. Refresh the data and the golden cases after skills or `mn-sdk` are released.
`--keep-sdk` refreshes only the mn-motifs and mn-skills entries and keeps the
bundled SDK data. Generated `dependencies.packages` declare `mn-sdk` once, with its
components as `extras`. The earlier names (`mirrorneuron-python-sdk`,
`mn-blueprint-blocks`) are only accepted in existing blueprints. The whitelist of public
Agent Skills belongs to `mn-sdk` (`contracts/public_skills.json`); Synapsy only reads it.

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
6. generate and verify a blueprint through an explicit `create` command

It also updates an existing blueprint, through an explicit `update` command with the same
stages. An update writes only the files that changed, and only after a private copy passes.

The key behavior is recomposition. Synapse should reassemble existing modules to solve different problems rather than hardcoding one fixed workflow.
Keep analysis separate from file creation. Steps 1-4 are the model's
`synapsy.draft.v1` draft (problem reading, selections with reasons, topology),
checked deterministically against the catalog in step 5 before a fill stage writes
the full plan. `--plan-only` saves the draft for review; `--plan` resumes it.

## Repository Boundaries

Respect the existing MirrorNeuron separation of responsibilities:

- `mn-motifs` owns reusable agent templates and motifs.
- `mn-skills` owns reusable skill packages.
- `mn-blueprints` owns deployable workflow blueprints.
- `mn-sdk` owns runtime authoring contracts and reusable blocks.
- `Synapse` owns planning, recommendation, validation, and blueprint generation.

Keep edits in this repository. `MirrorNeuron`, `mn-sdk`, `mn-cli`,
`mn-api`, and the agent, skill, and blueprint repositories are read-only references.

Do not move domain logic into shared agents or skills just because Synapse needs it. Domain prompts, policy choices, scenario data, customer assumptions, and final artifact semantics belong in the generated blueprint.

Do not make Synapse a runtime scheduler. MirrorNeuron remains responsible for executing workflows.

## Implementation Guidance

Keep the implementation small and inspectable.

The "Implementation ownership" section of `SPEC.md` says which module owns what.

Prefer deterministic catalog discovery, assembly, and validation. Models propose
typed plans; they do not control file writes or runtime execution. Keep LLM use
optional and configured through named environment variables or explicit config.
Discover new catalog entries dynamically instead of hardcoding component lists.
Static verification must not import blueprint code. SDK compilation is explicit
and opt-in because blueprint code can execute during compilation.

## Coding Rules

- Prefer typed Python models for problem briefs, catalog entries, and composition plans.
- Prefer structured parsing of JSON and Markdown front matter over ad hoc string slicing.
- Keep generated decisions explainable with references to existing agents, skills, blueprints, or user constraints.
- Keep provider adapters separate from orchestration logic. Agent mode and provider mode
  share the request and review functions; do not give either its own checks or prompts.
- When the SDK's handler, worker or authoring contract changes, update the instructions in
  `create/composition.py` with it, and prove them with a golden case and `--prepare`.
- Do not hardcode OpenAI, Anthropic, or any other provider into the core planner.
- Do not store credentials, tokens, cookies, private keys, or customer secrets in this repository.
- Do not claim a blueprint scaffold is runnable until tests or smoke checks prove it.

## Testing Guidance

Favor deterministic tests that work offline.

Use Python 3.12 or newer in an environment with the `dev` extra
(`python -m pip install -e '.[dev]'`):

```bash
python -m pytest -q
ruff check src tests scripts
ruff format --check src tests scripts
python -m build
```

Set `SYNAPSY_TEST_RUNTIME_PYTHON` only for optional local SDK compilation,
preparation and block qualification. After an intended change to plans or the
bundled catalog, regenerate the golden replay cases (`tests/golden/README.md`). Default tests must not require live provider access.

Maintain coverage for:

- catalog discovery finds agents, motifs, skills, reference blueprints, and SDK blocks
- workflow motif bindings and handler pins follow the SDK's expansion rules
- missing catalog paths produce clear validation errors
- selected agents and skills must exist before validation passes
- code-generation or shell-driving plans require an explicit sandbox note
- dynamic regions, auto-fix, worker access and public skills follow the SDK's rules and the
  user's authoring options
- agent sessions work without a provider, and `setup` leaves folders it does not own alone
- LLM-capable plans use named config and do not hardcode provider credentials
- updates preserve undrafted steps and files, refuse a blueprint that changed, and undo a failed write
- generated packages pass verification and preserve their declared contracts
- malformed input, unsafe paths, and provider failures produce clear diagnostics
- wheel and sdist builds contain the standalone package and its reference data

Provider-backed tests should be optional smoke tests only.

## Documentation Guidance

Keep `SPEC.md` aligned with implementation. If the Python API, CLI, or scaffold shape changes, update the spec in the same change.

When adding examples, make clear whether they are:

- implemented behavior
- target behavior
- illustrative pseudo-code

Distinguish static verification, SDK compilation, and actual runtime execution.
Do not imply that passing static checks proves a blueprint's runtime behavior.
