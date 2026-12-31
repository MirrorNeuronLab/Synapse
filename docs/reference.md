# Create and verify in detail

Options, checks and configuration behind the [README](../README.md). [SPEC.md](../SPEC.md) holds the contracts and limits.

## Create with a configured model

Agent mode needs none of this. For scripts and CI, use the provider-shaped JSON from `mn-system-tests/tests/fixtures/models/`:

```sh
synapsy create \
  'Review incident evidence, identify gaps, and publish a structured report' \
  --model-config ../mn-system-tests/tests/fixtures/models/nemotron-3.5-super-vl-remote.json \
  --workspace .. \
  --id incident_review \
  --name 'Incident Review' \
  --tagline 'Assess incident evidence and identify gaps' \
  -o ./incident_review
```

Set the environment variable named by `provider.options.apiKeyEnv` before use.
Authoring connection settings and credentials are not copied into the blueprint.
The authoring model and the blueprint's runtime model settings are separate.

### Draft and fill

Model composition has two stages, each a typed proposal that Synapsy checks
deterministically:

1. **Draft** (`synapsy.draft.v1`): the model reads the problem (inputs, outputs,
   constraints, side effects), selects catalog components with a reason for each
   (exact catalog id and version), and proposes a topology of steps implemented by
   a selected block, a selected workflow motif slot, or blueprint handler code.
   Selections must exist in the catalog; steps must form a DAG; motif slots must
   all be bound. Identity options and the brief are set by Synapsy, not the model.
2. **Fill**: the model turns the draft into a complete plan, seeing full
   definitions only for what was selected. The plan must keep the draft's steps,
   dependencies, blocks and motif bindings, and its `references` are set from the
   selections. The whole package is then verified.

Each stage repairs only its own failures, with its own budget (`--attempts`,
default 2, maximum 5, per stage). With `--strict`, warnings are fed back too.
Synapsy assembles documents deterministically, verifies the complete staging
folder, then publishes it with `.synapsy/draft.json` beside the plan. Transport
errors fail without automatic retries. Failed model calls never become mock plans.

### Review the draft first

To review the draft before anything else is generated:

```sh
synapsy create 'Assess supplied evidence' \
  --model-config ./models.json --plan-only -o ./review.draft.json
# Edit or approve the draft, then fill it (one more model stage) and create:
synapsy create --plan ./review.draft.json --model-config ./models.json -o ./review
```

`--plan` also accepts a full plan (`synapsy.plan.v1`), used unchanged without a
model; `--plan draft --model-config ... --plan-only` saves that full plan instead.

### Other sources

Other explicit creation sources:

```sh
# Deterministic authoring of the assessment/publication recipe.
synapsy create 'Assess supplied evidence' --offline -o ./assessment

# Preserve a selected text-based reference's implementation and role paths.
synapsy create --template /path/to/reference --id review_copy -o ./review_copy
```

`--offline` means no model call during authoring. Its assessment block still needs
an operator-configured runtime model. This is a supported assessment workflow,
not an implementation of arbitrary software described in a brief. Use model
composition or a concrete plan for other workflow shapes.

The output parent must exist. `create` never overwrites an existing output path. The
accepted plan, verification report and provenance are recorded under `.synapsy/`.
Review generated domain code and run its behavior tests before live use.

### Add to the runtime

When the `mn` command is installed, `create`, `update` and `agent submit` run
`mn blueprint import` on the finished blueprint. It joins the runtime's custom blueprints and
can then be used by its ID. The runtime keeps its own copy, so later edits to your folder
need another import.

| `runtime.status` in JSON | Meaning |
| --- | --- |
| `added` | The runtime has it. `replaced` is true when it took the place of an earlier import |
| `skipped` | You passed `--no-import` |
| `no_runtime` | No `mn` on `PATH` or in `$MN_HOME/bin` (default `~/.mn/bin`) |
| `failed` | See `reason`. Run the command in `retry` after you correct it |

A failed import does not change the exit code or the blueprint. The usual reason is that the
runtime's configured catalog already has a blueprint with the same ID; use another `--id`.

## Update an existing blueprint

An update changes a blueprint folder from a description of the change. Choose who does the
writing:

|                | Your coding agent                  | A configured model          |
| -------------- | ---------------------------------- | --------------------------- |
| Command        | `synapsy agent update`, then `synapsy agent submit` | `synapsy update` |
| Needs          | Claude Code, Codex or another agent | `--model-config`, and its key |
| Good for       | Larger changes, and running tests before they are applied | Scripts, CI and small changes |

Both use the same two stages and the same checks. Commit the blueprint first, so that you can
review the update as a diff.

### With your agent

Ask the agent, or run the steps yourself:

```sh
synapsy agent update ./review 'Also list the main risks'
# Write draft.json in the session folder as TASK.md says, then:
synapsy agent submit ./review.synapsy-session
# Edit the files in the session's blueprint/ folder, run its tests, then:
synapsy agent submit ./review.synapsy-session --compile --prepare --python /path/to/runtime/venv/bin/python
```

Each command prints JSON. `status` says what comes next, `read` and `write` name the files,
and `then` is the next command:

| `status`            | Exit code | Meaning                                                      |
| ------------------- | --------- | ------------------------------------------------------------ |
| `write_draft`       | 0         | The session started. Write `draft.json`                      |
| `correct_draft`     | 1         | Correct the draft as `problems` says, and submit again       |
| `edit_blueprint`    | 0         | The draft is accepted. Edit the copy in `blueprint/`          |
| `correct_blueprint` | 1         | Correct the copy as `problems` says, and submit again        |
| `updated`           | 0         | The changes are applied. `files` lists them                  |

The final result also names changed files that the draft did not mention (`not_in_draft`) and
the folder with the replaced files (`previous_files`).

The session folder is `<blueprint>.synapsy-session`, with a number if that name is taken. It
stays after the update. Delete it when you are done, and do not commit it. `--session` puts it
elsewhere, outside the blueprint.

### With a configured model

```sh
synapsy update ./review 'Also list the main risks' --model-config ./models.json
synapsy update ./review --request-file ./change.md --model-config ./models.json -o ./review_v2
```

See [Model configuration](#model-configuration). The model receives the blueprint's documents
and the files that the change needs. Do not send a private blueprint to a provider you would
not share it with.

To review each stage before the next:

```sh
synapsy update ./review 'Also list the main risks' \
  --model-config ./models.json --plan-only -o ./risks.draft.json
synapsy update ./review --plan ./risks.draft.json \
  --model-config ./models.json --plan-only -o ./risks.change.json
synapsy update ./review --plan ./risks.change.json
```

The first command saves the draft, the second the exact change, and the third applies it
without a model. A saved change applies only to the blueprint version it was made for.

| Exit code | Meaning                                                                     |
| --------- | --------------------------------------------------------------------------- |
| `0`       | The update was applied, or the plan was saved                               |
| `1`       | The result did not pass verification. Nothing was written                   |
| `2`       | Argument, provider or I/O error, or an answer that stayed invalid. Nothing was written |

### Improve a policy from earlier runs

A handler step can follow a [policy](#policies). When its runs get worse, make an
`improvement-request` with `run_experience_skill`. It holds only the fields you share. Read it
before you send it to a provider, then:

```sh
synapsy agent update ./review 'Handle a slow journal' --evidence ./request.json
synapsy update ./review 'Handle a slow journal' --evidence ./request.json --model-config ./models.json
```

Such an update may change only `policy.json` and the version in `manifest.json`. The report
lists each limit, range or option that the new version loosens, as `policy.loosened`. Synapsy
checks the structure of the new policy, not whether it works better. Rehearse the old and the new version
with `rehearsal_trials_skill` before you accept it.

### Options

| Option | Use with | Effect |
| --- | --- | --- |
| `-o PATH` | both | Write the result to a new folder and leave the original as it is. With `--plan-only`, the JSON file to save |
| `--request-file PATH` | both | Read a longer request from a file |
| `--evidence PATH` | both | [Improve a policy](#improve-a-policy-from-earlier-runs) from an improvement request. Pass it again with a saved draft |
| `--id`, `--name`, `--tagline` | both | Set the identity. The model does not change it |
| `--dynamic`, `--no-dynamic` | both | Require or forbid steps added during a run |
| `--auto-fix`, `--no-auto-fix` | both | Require or forbid an advisor model that repairs failed steps |
| `--allow-skill NAME` | both | Allow one more [public skill](#public-skills) |
| `--strict` | both | Refuse a result with warnings |
| `--attempts N` | both | Answers allowed per stage: 2 by default for `update`, 5 for `agent update` |
| `--workspace`, `--catalog-config` | both | Select the [catalogs](#catalogs) |
| `--plan`, `--plan-only`, `--model` | `update` | Review stages, and select a model |
| `--compile`, `--prepare`, `--python` | `update`, `agent submit` | [Check with the SDK](#compile-and-prepare-with-the-sdk) before writing |
| `--no-import` | both | Do not add the result to the [installed runtime](#add-to-the-runtime) |
| `--session PATH` | `agent update` | Choose the working folder |
| `--format` | `update` | Print the report as `text`, `json` or `markdown`. `agent` commands always print JSON |

"Both" means `update` and `agent update`. When you leave out `--dynamic`, `--auto-fix` or
`--allow-skill`, the blueprint keeps what it has unless the request asks for a change.

### Undo an update

If the blueprint is in Git, review and discard the update there. Otherwise copy the previous
files back:

```sh
cp -R ./review/.synapsy/previous/files/. ./review/
```

Then delete the files that the update added. They are under `files.added` in the last entry of
`updates` in `.synapsy/provenance.json`. Only the last update can be undone this way.

### When an update fails

| Message | What to do |
| --- | --- |
| `The blueprint changed after this update started` | Someone edited it meanwhile. Start a new update |
| `catalog version of … is …` | The draft names another version than the selected catalog. Use the version in the message. Run every command of a session from the same folder, or pass `--workspace` to `agent update`, because Synapsy looks for a workspace from the current folder |
| Errors in files you did not ask to change | The blueprint had them before. An update must correct them; see them first with `synapsy verify` |
| `The blueprint is not the version this change was made for` | The saved change is for another version. Make a new one |
| `No valid … after … submissions`, or an answer that stays invalid | Split the request, raise `--attempts`, or let your agent do it |

A new or updated catalog skill must also be installable where the blueprint runs. The catalog
can list a version that your package index does not have yet.

### How it works

1. **Update draft** (`synapsy.update-draft.v1`): the model sees the manifest, role documents,
   current steps, file list, verification findings, and each declared component beside its
   catalog version. It answers with the whole workflow after the update, the components it
   adds, the files it will add, change or delete, and other files it needs to read. A step
   that disappears without being named in `removed_steps` is an error.
2. **Change** (`synapsy.change.v1`): the model sees the documents and the files the draft
   names. It answers with JSON operations, text replacements, new files and deletions. An
   agent edits a complete working copy instead.

Synapsy applies the change to a private copy and compares it with the draft: steps,
dependencies, blocks, motifs, run-time changes and public skills must match, and only files
the draft marks may be deleted. Then the whole copy must pass verification. Synapsy does not
run the blueprint's tests.

A copy that passes is written back file by file. Unchanged files are not touched, including
binary files, and JSON documents keep their key order. Git data, environments, caches and
other hidden or generated folders are not read or written. If a write fails, the earlier files
are restored.

| File in `.synapsy/` | Holds |
| --- | --- |
| `update.json` | The last update's draft |
| `provenance.json` | Every update: request, date and files |
| `verification.json` | The latest verification report |
| `previous/files/` | Files that the last update replaced or deleted. Git ignores it |
| `plan.json`, `draft.json` | How `create` made the blueprint, if it did |

## Policies

A policy is a graph of approved operations with checks, alternatives and limits. One handler
step follows it without a model, or lets a local model choose among its options. The model
proposes one when a step has loops, waits, several ways to get a result, or changes that must
happen once and be confirmed. You can also ask for one.

| File in `payloads/config/policies/<name>/` | Holds |
| --- | --- |
| `policy.json` | The graph |
| `operations.json` | What the step's code can do, and which operations change something |

The step names its policy in `run.with.policy`, and its worker selects the motif
`mn-motifs.policy_step@1`. The handler calls `run_policy_step` from `mn_sdk.blueprint.motifs`.
Policies are offered when the selected catalog has this motif. The bundled catalog doesn't have it
yet, so pass `--workspace` with a checkout that does.

`synapsy verify` runs the rules of the motif on both files. It finds loops without a limit,
changes that nothing proves, and endings that can't be reached. It can't tell whether the
conditions are the right ones. Rehearse a policy before you use it.

## Public skills

Public skills are third-party instructions. Only the ones on the SDK's whitelist
(`mn_sdk/contracts/public_skills.json`) can be allowed, each pinned to a reviewed commit:

```sh
synapsy catalog --kind public_skill
synapsy catalog --kind public_skill --search 'control a web browser'
synapsy create 'Compare vendor pages' --allow-skill agent-browser \
  --model-config ./models.json -o ./vendors
```

An allowed skill is declared in the blueprint, so it stays on for the whole job. The
whitelist guides Synapsy. The SDK itself does not enforce it, and `verify` reports a skill
outside it as a warning.

A blueprint can also let its agents load more skills while they run, with `dynamic_skills`
in `dependencies.json` and the operator's `$MN_HOME/skills/catalog.json`. Only compiled Wasm
steps can do that. Synapsy writes Python container workers, so it never turns this on itself;
`verify` checks it in blueprints that do.

## Model configuration

For native provider routing through [LiteLLM](https://docs.litellm.ai/docs/):

```sh
python -m pip install '.[llm]'
```

OpenAI-compatible endpoints, including the supplied OpenRouter and remote
Nemotron fixture formats, work with the base installation. The optional LiteLLM
adapter supports its native providers. Provider/model availability is determined
by your configuration and installed adapter. Tests do not need live providers.

See [compatible.json](../examples/models/compatible.json) and
[native.json](../examples/models/native.json). A compatible endpoint example:

```json
{
  "provider": {
    "openai-compatible": {
      "options": {
        "baseURL": "http://localhost:8000/v1",
        "apiKeyEnv": "SYNAPSY_MODEL_KEY"
      },
      "models": {
        "your-model-id": {
          "model": "openai/your-model-id",
          "timeout_seconds": 120,
          "max_output_tokens": 8192
        }
      }
    }
  }
}
```

Omit `apiKeyEnv` for an intentionally unauthenticated local endpoint; declared
variables must be set. Select `--model provider/model-id` for multi-model files.
Supported model options include `temperature`, `extra_body` and
`hardware_safe_max_output_tokens`; the smaller output limit wins. Set
`"response_format": "json_object"` or `"json_schema"` when the endpoint supports
structured output (default `none`); replies are validated the same way either way. Literal API keys
and credential-bearing URLs are rejected. Explicit `adapter: "litellm"` enables
native routing; it is the default when no baseURL is supplied.

## What verification checks

Static verification is offline and never imports or executes blueprint Python.
It reports severity, rule code, file, JSON pointer or line, and an actionable fix:

- Layout, missing/duplicate role documents, strict JSON and duplicate properties,
  canonical schemas, extensions, legal references, traversal and symlinks.
- Identity and semantic version; readable name and its length; the canonical
  single-line tagline limit of **1–80 Unicode characters**. The SDK has no name
  maximum; 60 characters is an authoring recommendation, reported as a warning.
- Logical DAGs, cycles, references, physical graph links, missing implementations,
  frozen worker defaults, required agent inputs and inherited stereotypes.
- Dynamic regions, templates, limits and auto-fix; what each worker may reach (sandbox
  policy, WebAssembly grants and skill selections); runner and template names the SDK
  has renamed; and whether a worker can build its image and receives the code it runs.
- [Policies](#policies): the graph and its operations, a policy that no step uses, a step that is
  too short for its policy, and operations that the step's code never names.
- Block API versions, config schemas, hooks, adapters, upstream dependencies,
  finite deadlines, publication contracts and required component declarations.
- Versioned skills, agents and SDK components against the selected catalogs.
- Output artifacts, primary consistency, embedded schemas, named model configs,
  Python syntax, missing hooks, public SDK imports, obvious stubs, credential
  patterns and sandbox documentation for shell-driving code.
- Documentation/tests presence, file tree, code counts, and explicit check coverage.

### Compile and prepare with the SDK

For the actual installed SDK compiler, and its preparation step:

```sh
synapsy verify ./incident_review --workspace .. \
  --compile --prepare --python /path/to/runtime/venv/bin/python
```

`--prepare` runs the SDK's `prepare_blueprint` into a temporary bundle that is
discarded, and reports its fingerprint, node and edge counts. It stages motif and
WIT components and can fetch declared remote WIT components. Synapsy passes its
local `mn-motifs` path as `MN_MOTIFS_ROOT` unless you set it.

Compilation is opt-in because StepSpec modules can execute code. Use trusted code
and the intended SDK/components. The SDK compiles through its native `mn-sdk`
binary: install it beside the selected Python or set `MN_SDK_BIN` to its path. The deadline defaults to 60 seconds (`--timeout`).
Synapsy does not submit jobs, install dependencies or start services. The same
gates are available on `create --compile --prepare --python ...` before publication.

### Limits of a pass

Static success and SDK compilation do not establish domain correctness, model
quality, external service availability or successful live execution. Run behavior
tests in the intended environment and qualify live workflows separately. The
credential scan is targeted authoring validation, not a complete security audit.
Reports distinguish performed checks from these unqualified conditions.

Save reports outside the inspected blueprint. JSON stdout is a single document
without progress output. `NO_COLOR=1` disables colors; `--no-layout` hides the
terminal file tree. Strict mode treats authoring warnings as failures.

## Catalogs

```sh
synapsy catalog --workspace ..
synapsy catalog --workspace .. --kind block --format json
synapsy catalog --workspace .. --kind skill --search 'evidence document review'
```

`--search` lists only entries that match, best first, matching word forms such as
plurals and `-ing` endings against names, descriptions and documentation.

Discovery runs each command and reads:

- `mn-motifs/index.json` (`mn-motifs.index.v1`) and the `agents/<name>/agent.json`
  runtime-node templates its `kind: "agent"` entries pin by `sha256`. Workers reference
  them as `mn-motifs.<name>@<version>`, for example `mn-motifs.worker_python_docker@1`.
  Agent templates are not packages, so `dependencies.json` does not list them.
- The same index's `kind: "workflow"` graphs and `kind: "handler"` WebAssembly
  components, listed as catalog kind `motif` after their `sha256` pins are verified.
  Workflow motifs (fork/join, linear, verification review, choice, fallback,
  bounded child rounds) are reusable topologies: `workflow.motifs` binds each slot to
  a step and its registered agents. Handler motifs are pinned in
  `dependencies.motifs` and selected with a worker's `with.motifs`.
- `mn-skills/*/pyproject.toml` and bounded README excerpts. Versions come from
  `mn-deploy/package-index/python-packages.toml` beside the checkout, so only published
  skills are offered.
- Skills with a `wasm/Cargo.toml` also list their WIT dependency name, component version and target on the same catalog entry.
- The unified `mn-sdk/python` project: schemas, public authoring contracts, and the
  data-only `mn_sdk.blocks.catalog()` and component catalogs, read in an isolated
  subprocess. New blueprints declare the one package `mn-sdk`, with the components they
  use as `extras`, such as `blueprint-blocks` or `web-ui`. The earlier per-component
  names (`mirrorneuron-python-sdk`, `mn-blueprint-blocks`, `mn-python-sdk-*`) are still
  recognized in existing blueprints and are not offered for new ones.
- The SDK's whitelist of public Agent Skills, listed as kind `public_skill`.
- WIT-only skills: a `SKILL.md` and `wasm/` without `pyproject.toml`.
- `mn-blueprints/index.json`, when available, or configured reference directories.
  The standalone package bundles the reference blueprints' manifests and bounded
  role documents, so similar blueprints inform composition without a checkout.

This workspace's runtime consists of `MirrorNeuron`, `mn-sdk`, `mn-cli` and
`mn-api`. Synapsy uses SDK-owned authoring contracts; no `mn-runtime` directory is
assumed. These repositories remain read-only.

### Catalogs in other locations

For separate locations, write a catalog config:

```json
{
  "sdk": "/path/to/mn-sdk",
  "agents": ["/path/to/mn-motifs"],
  "skills": ["/path/to/mn-skills"],
  "blueprints": ["/path/to/mn-blueprints", "./private-reference"],
  "blocks": ["./additional-block-definitions.json"]
}
```

```sh
synapsy create 'Your problem' --model-config ./models.json \
  --catalog-config ./catalogs.json -o ./new_blueprint
```

Paths resolve relative to this file. Additional block catalogs use the SDK's data
contract: `id`, `summary`, `execution`, `config_schema`, `required_hooks`,
`optional_hooks`, and `capabilities`. New implementations must also be installed
in the target SDK. Unknown required extensions still need SDK/schema support.

Missing configured paths, malformed catalogs and duplicate identities fail
clearly. Without a local source for a catalog kind, the standalone package uses
its labeled versioned reference snapshot. This is not evidence of what a runtime
has installed. Explicit empty lists disable a kind. New components are discovered
through their owning metadata; no selection list needs editing in Synapsy.

## Qualify generated output

The default suite is offline, including golden replay cases in `tests/golden`
(recorded model replies per stage through to a verified package; see its README to
regenerate). To additionally compile and prepare generated output and the golden
cases, and test real SDK block composition/replay with synthetic I/O, without
launching a job (set `MN_SDK_BIN` if the native binary is not beside that Python):

```sh
SYNAPSY_TEST_RUNTIME_PYTHON=/path/to/runtime/venv/bin/python python -m pytest
```

### Refresh the bundled reference data

Public APIs live in `synapsy.catalog`, `synapsy.create`, `synapsy.update`, `synapsy.agent` and `synapsy.verify`.
Provider clients implement `ModelClient`. See [SPEC.md](../SPEC.md) for contracts and
limits. Refresh bundled reference data explicitly, then review and test it:

```sh
python scripts/sync_contracts.py --workspace /path/to/mirror-neuron-set
```

This downloads the published wheel of every skill, because the bundled descriptions must
match what a co-worker installs. A skill that was never published is skipped. Refresh
again after skills or `mn-sdk` are released, and regenerate the golden cases.

`data/provenance.json` records source revisions and content hashes. Builds produce
installable wheels and sdists; they do not publish to a public package index.
