# Synapsy implementation specification

Synapsy is a standalone Python 3.12+ distribution, import package and executable
named `synapsy`. It composes, generates, updates and verifies canonical MirrorNeuron
format-v1 blueprints. MirrorNeuron owns scheduling and workflow execution. Runtime
repositories and operator catalogs are read-only inputs. A finished blueprint reaches the
runtime only through its own `mn blueprint import` command.

## Implemented interfaces

- `synapsy create [BRIEF] -o PATH`: choose exactly one of `--model-config`,
  `--offline`, `--plan`, or `--template` (or `--plan DRAFT` with `--model-config`). Identity options, `--brief-file`, bounded
  `--attempts`, `--strict`, `--plan-only`, and opt-in `--compile` and `--prepare` are supported.
  `--dynamic/--no-dynamic`, `--auto-fix/--no-auto-fix` and repeatable `--allow-skill` set
  the authoring options.
- `synapsy agent start BRIEF -o PATH` and `synapsy agent submit SESSION`: composition by the
  host agent's own model through files; same options, `--attempts` 1–20 (default 5).
- `synapsy update BLUEPRINT [REQUEST]`: change an existing blueprint in place, or into `-o PATH`.
  A request or a saved update draft needs `--model-config`; a saved change needs none. Identity,
  authoring, `--plan-only`, `--attempts`, `--strict`, `--compile` and `--prepare` options as in
  `create`.
- `synapsy agent update BLUEPRINT REQUEST`: the same with the host agent's own model;
  `agent submit` continues it.
- `synapsy setup [--agent claude|codex] [--check]`: installs, updates or reports the
  packaged agent skill.
- `synapsy verify FOLDER`: static detailed reports; optional `--strict`, `--compile`, `--prepare`,
  `--python`, `--timeout`, `--report`, and terminal `--no-layout`.
- `synapsy catalog`: current entries, optional kind filter and relevance ranking
  (`--search` lists only matching entries, best first).
- `create`, `update`, `agent start` and `agent update` accept `--no-import`
  ([Runtime import](#runtime-import)).
- Commands accept `--workspace`, `--catalog-config`, and `--format text|json|markdown`.

Typer handles parsing/help/completion; Rich handles terminal presentation. JSON
stdout contains one document. Exit codes: 0 passes selected checks, 1 fails
verification, 2 indicates configuration or operational failure. Strict mode fails
warnings without misclassifying them as SDK schema violations.

## Implementation ownership

| Module | Responsibility |
| --- | --- |
| `models.py` | Typed plans, findings and reports |
| `catalog.py` | Discovery, identities, versions and ranking |
| `schemas.py` | Local schemas, frozen defaults and public authoring API |
| `agent.py` | Agent sessions: requests and answers as files, no model call |
| `skill_setup.py`, `skills/` | The packaged agent skill and its installation |
| `extension.py` | Requests of the MirrorNeuron runtime's `synapse` extension |
| `llm.py` | Provider config and transport adapters |
| `wiring.py` | Block default-implementation dependency table, shared by checks and planner |
| `create/` | Plan construction, model composition, file assembly and atomic publication |
| `update/` | Reading an existing blueprint, update drafts and changes, review and in-place writes |
| `templates/` | Packaged test source included in generated blueprints |
| `verify.py`, `checks/` | Deterministic checks and opt-in SDK compilation |
| `runtime.py` | Adding a finished blueprint to an installed runtime through `mn` |
| `reporting.py`, `cli.py` | Output and command boundaries |
| `data/` | Versioned standalone references and provenance |

There is no scheduler or MCP server in this package.

## Catalog and schema contracts

An explicit workspace/config takes precedence over nearest-ancestor discovery.
Config paths resolve relative to the config file. Ranking is deterministic: query
terms (lowercased, stop words removed, lightly stemmed) score by the strongest
field they appear in: identity and names (3), description, summary and motif slots
(2), documentation, hooks and capabilities (1). Only matching entries are returned. Agent templates are the
`kind: "agent"` entries of the `mn-motifs.index.v1` index, each pinned by `sha256`
and named `mn-motifs.<name>@<version>`; they are not packages. The index's
`workflow` graphs and `handler` components are catalog kind `motif`, verified
against their pins; a workflow graph's slots, flows and parent slots are validated
and kept as `metadata.graph`. Unknown future motif kinds are skipped. Skills use pyproject
metadata. Skill and `mn-sdk` versions come from the release list beside the checkout
(`mn-deploy/package-index/python-packages.toml`), because packages are published under
their own numbers; Git tags are never used. Without that list, only a version written in
`pyproject.toml` counts. A package with no known release has an empty version and
`metadata.unpublished`; it is never offered, and a draft that selects it is refused.
These versions are separate from agent/block API majors. The SDK is the unified `mn-sdk` Python project (`mn-sdk/python`, or a
configured `sdk` naming the checkout or that folder). Its current package entry is
`mn-sdk`, whose `metadata.extras` and `metadata.components` come from the SDK's data-only
catalogs. The earlier distribution names stay known with `metadata.superseded_by`; they are
accepted in existing blueprints and never offered to a composer. The SDK's
`contracts/public_skills.json` whitelist supplies kind `public_skill`: id, reviewed commit as
version, and the exact dependency records to declare.
For a skill with a `wasm/Cargo.toml`, the same entry includes the WIT name,
component version and target under `metadata.wit`. Lookups accept its WIT name
and its Python distribution name. Reference inventories use canonical manifests
and authoritative indexes. Bundled reference blueprints carry their manifest and
role documents of at most 16,000 characters each (`metadata.role_documents`).

Blocks (`mn_sdk.blocks.catalog`) and components come from the SDK's public
data-only catalogs in one bounded isolated subprocess with bytecode writes disabled. Additional JSON block definitions can
extend authoring support without editing the planner. This does not install the
corresponding implementation or extend the SDK's runtime extension support.

Configured sources replace the corresponding bundled reference kind. A missing
explicit source is an error. Without a configured or discovered source, the
packaged versioned reference catalog is the documented standalone input, labeled
as such. Explicit empty catalog lists disable that kind. No remote catalog fetch
or dependency installation happens during commands.

Canonical identifiers resolve against the selected local Draft 2020-12 registry.
The same SDK supplies `x-mn-compilation-defaults`, literal public `mn.blueprint.v1`
exports and registered runners. Source directories are used when configured;
otherwise packaged reference data is used. `scripts/sync_contracts.py` explicitly
refreshes the snapshot and records source revisions and file hashes. It takes each
skill's documentation and requirements from the published wheel, not from the source.

## Composition contract

`BlueprintPlan` is a strict Pydantic model with `plan_version=synapsy.plan.v1`.
It contains identity, release, tagline, description, rationale, references,
acceptance criteria, sandbox notes, workflow, execution, contracts, configuration,
dependencies, extension registrations and text assets. Optional legal references,
role paths and extension paths preserve valid reference layouts.

Model composition is staged. `CompositionDraft` (`draft_version=synapsy.draft.v1`)
holds the brief, optional identity constraints, a `ProblemBrief` (summary,
inputs, outputs, constraints, side effects, whether a model or code is needed),
`selections` (kind, exact catalog id and version, reason) and a `topology` of steps
(id, needs, purpose, implementation `block`, `motif` or `handler`, `uses`) plus the
workflow motifs with every slot bound to a step. Draft checks require existing
catalog entries at their catalog versions, no duplicate selections, a DAG of known
steps, block and motif steps that use selected components, handler steps with no
`uses`, and complete singly-bound motif slots. Synapsy sets the draft's brief and
identity constraints itself.

Stage 1 receives the draft schema, block purposes and hook/capability slots without
config schemas, all motif graphs, ranked skills/agents/references with bounded
documentation and reference role documents. Stage 2 receives the draft, the plan
schema, full definitions of the selected components and all SDK packages and
motifs, role schemas and public SDK APIs. The filled plan must keep the draft's
identity constraints, step set, authored dependencies, block per block step and
motif slot bindings; its `references` are replaced by the selections. The plan is
then verified as a package. Models propose data, not executable instructions.
Each stage repairs only its own deterministic failures, within its own `--attempts`
bound; under `--strict`, warnings are repair feedback too. Transport failures
surface immediately; no replacement mock plan is produced.

`create --plan-only` with `--model-config` and a brief saves the validated draft.
`--plan` accepts a draft (filled with `--model-config`, saving the full plan under
`--plan-only`) or a full plan (used unchanged; `--model-config` is then an error).
A blueprint created from a draft records `.synapsy/draft.json` and a draft hash.

The explicit offline recipe composes structured assessment with JSON publication.
Its prompt contains the problem, runtime model selection remains operator-owned,
outputs are schema-constrained, and limits are finite. Synthetic examples and
output-contract tests are included. Offline authoring is distinct from model-free
execution and from implementing arbitrary domain software.

Reference creation preserves text payloads, legal files, role paths, extension
registrations and documentation. It changes requested identity values, not
identifiers embedded in domain code. Binary reference assets are unsupported by
the text-plan interface and produce an error. Custom Python remains subject to
review and runtime isolation.

File generation uses a sibling staging directory and only publishes a passing
package. Existing destinations are rejected. The destination name is reserved
before rename; failures clean staging without replacing existing content.
`create` has no force/overwrite mode. Role collisions, traversal, and excluded hidden
code directories fail. Standard text assets may include `.gitignore`,
`.env.example`, `.python-version`, and `.gitkeep`. README/SPEC assets may
explicitly preserve reference docs.

`.synapsy/plan.json`, `draft.json` (model drafts), `verification.json`, and `provenance.json` record the plan,
completed checks, generator version, plan/catalog hashes and schema source. These
are authoring metadata, not runtime receipts. They are excluded from static
inventory to avoid recursive reports. A Job's GPU allocation belongs to the
runtime and is reused within that Job, without a per-use reservation layer.

`AuthoringOptions` (`dynamic`, `auto_fix`, `public_skills`) belongs to the user. `true`
requires a feature, `false` forbids it and `null` leaves it to the draft; public skills must
be on the whitelist and named. Synapsy writes the options into the draft itself. A draft may
carry `topology.dynamic` (reason, templates, regions) and `topology.auto_fix` (reason,
actions, steps, templates), and steps may name `public_skills`. Checks require handler
controllers, declared templates, an exit that needs its controller for `replace_path`, no
exit for `checkpoint_fanout`, and templates for auto-fix exactly when it substitutes or
replans. The filled plan must keep those values and copy each skill's records unchanged.
Instructions for a feature are sent only when the draft uses it. A filled plan cannot turn on
`dynamic_skills`, because only a compiled Wasm step can load skills while it runs.

A handler step may name a `policy` (name, reason). Its draft must select the handler motif
`mn-motifs.policy_step`, and the filled plan must set `run.with.policy` and select the motif in
that step's worker. `create/policies.py` holds the instructions; drafts hear about policies only
when the catalog offers the motif, and the format is sent only when the draft uses one.

Python workers build their image from `payloads/docker_worker/Dockerfile`, so generated
blueprints include it and name the built image, never a public one. Handler references are
module names whose module defines `run(context, **options)`.

## Update contract

An update has the same two stages. `UpdateDraft` (`synapsy.update-draft.v1`) holds the request,
summary, behavior to keep, limitations, new side effects, added `selections`, the complete
`topology` after the update, `removed_steps`, `files` (path, action, reason) and `read`.
Synapsy derives the current topology from the role documents: a step is a block when
`mn.blocks` binds it, a motif step when `workflow.motifs` binds it, and otherwise a handler, which
includes StepSpec definitions. The draft checks are those of creation, except that components the
blueprint already uses need no selection. A missing step must be in `removed_steps`, and each
file action must fit the package.

`BlueprintChange` (`synapsy.change.v1`) holds, by package path, RFC 6902 `add`, `replace` and
`remove` operations on JSON files, exact single-occurrence text replacements, full texts and
deletions. A path has one kind of edit. Synapsy sets `base`, the hash of the package files the
change was made for, and rejects the change for any other version. Edits keep JSON key order and
indentation. An agent session gives the agent a byte-for-byte working copy instead.

Both forms end as an edited private copy, reviewed by `review_edits`: the identity the user gave
is written; the copy must differ from the original; the filled-plan checks compare it with the
draft; public skills and `dynamic_skills` the blueprint had may stay unchanged; only files the
draft marks may be deleted; hidden, generated and excluded paths cannot be written; and the
whole copy must pass verification, without errors that were there before. Files changed beyond
the draft's list are allowed and reported as `not_in_draft`.

With `--evidence`, an `improvement-request` of `run_experience_skill`, Synapsy sets
`improves_policy` in the draft. The topology must then stay as it is, and `update/improvement.py`
accepts only changed `policy.json` files, each with the same `id` and `inputs` and a new
`version`, and a new version in `manifest.json`. The evidence reaches the model as data and is
stored only in the agent session. Every update that changes a policy reports what the new version
loosens as `policy.loosened` notes. Synapsy does not rehearse a policy.

An in-place write first compares the blueprint with the snapshot the update started from and
stops when it differs. It stores the replaced and deleted files in `.synapsy/previous/files`, which
Git ignores, replaces each changed file by rename, and restores everything if a write fails.
Unchanged files, `.git`, environments and other excluded folders are not touched. Each write is
atomic; the set of files is not, so an interrupted process can leave a partial update, with the
earlier files in `previous`. `-o` publishes a new folder as `create` does. `.synapsy/update.json`,
`verification.json` and the `updates` list in `provenance.json` record the update without local
paths. Symlinks in the package are rejected. Synapsy runs no blueprint tests.

## Agent sessions

`agent start` writes `<output>.synapsy-session/` (or `--session`) with `TASK.md`, the stage's
context as separate JSON files, and `session.json` (`synapsy.session.v1`: stage, brief,
output, options, attempts). `agent submit` reviews `draft.json`, stores the checked draft as
`accepted-draft.json`, asks for `plan.json`, merges ordinary files from `files/` into it and
creates the blueprint. Requests and reviews are the functions that composition with a
configured model uses (`draft_request`, `review_draft`, `plan_request`, `review_plan`).
stdout is one JSON document with `status`, the paths to read and write, the next command and
any problems. Exit code 1 asks for corrections; 2 means the session cannot continue.
Synapsy calls no model and reads no provider setting here.

`synapsy setup` copies the packaged skill to `~/.claude/skills/synapsy` and
`~/.agents/skills/synapsy` with a content digest. It updates only its own unedited copy and
reports edited, foreign or linked folders without changing them.

## Runtime extension

`mn extension add synapse` installs this package inside the runtime, and `mn synapse` and the REST
API are its public interface. The runtime's native service runs `python -I -m synapsy.extension`
once for each request, with one JSON object on stdin: `operation`, `arguments`, and `root`, a
private folder that the service chose. stdout is `{"ok": true, "data": …}` or
`{"ok": false, "error": …}`. Operations are `session.start`, `session.submit`, `session.read`,
`verify`, `catalog` and `skill`.

The agent can be on another computer, so requests and replies carry files as `path` with `text` or
`base64`, and replies name no path of the runtime's machine. A session uses the functions of agent
mode and the bundled catalog. When `root/source` exists, `session.start` updates that copy. A plan
submission is complete: a file that it leaves out is gone. A finished reply names its `package`
folder, and the service adds that to the custom blueprints. Verification here is static.

## Runtime import

After `create`, `update` or `agent submit` has written a blueprint, Synapsy runs
`mn blueprint import <zip> --json`. It uses the `mn` on `PATH`, or else the one in
`$MN_HOME/bin` (default `~/.mn/bin`). The ZIP is temporary and holds the files verification
reads, without `.synapsy` or caches. `--plan-only`, drafts, corrections and `verify` never
import. `--no-import` turns it off; an agent session stores that choice when it starts.

The import never changes the exit code and never undoes the written blueprint. Machine-readable
results carry a `runtime` object whose `status` is `added` (with `blueprint_id`, `origin` and
`replaced`), `skipped`, `no_runtime`, or `failed` (with `reason` and `retry`). `origin` is
`custom`, or `catalog` when the configured catalog already holds identical content. `mn` has
180 seconds to answer. Synapsy starts no job. Tests hide the installed `mn`.

## Provider boundary

Configurations follow `mn-system-tests`: `provider.<name>.options.baseURL`,
`apiKeyEnv` and `models.<id>`. Metadata such as OpenCode `$schema`, `npm`, names,
`tools` and rate-limit annotations does not change the core planner. Requests are
sequential; Synapsy is not a shared rate-limit scheduler.

The base adapter uses bounded chat-completion requests to an explicit compatible
endpoint. Provider-routing prefixes are removed once for the HTTP model ID.
Native provider routing is an optional LiteLLM adapter. Both use per-call
credentials, finite deadlines, bounded output, no global environment mutation and
zero implicit retries. Redirects are disabled by the base HTTP adapter.

The smaller max-output/hardware-safe limit wins. `extra_body` cannot override
routing, prompts, output limits, streaming, output format or credentials.
Structured output is opt-in per model with `response_format`: `json_object`, or
`json_schema`, which sends the stage's schema (`synapsy_draft` or `synapsy_plan`)
in non-strict mode because plans contain open objects; the default `none` sends no
`response_format`. Replies are validated the same way in every mode. From a reply,
Synapsy takes a bare JSON object, the single fenced block, or the first JSON object
after prose; several fenced blocks are an error, and the strict JSON rules
(duplicate keys, finite numbers) still apply. Truncated responses
are rejected. Provider failure remains explicit. Native provider support is
qualified by the installed LiteLLM version and the operator's configuration.

Literal API keys and credential-bearing URLs are rejected. Named environment keys
are read at invocation and never included in generated artifacts. Authoring model
configuration is separate from runtime model configuration. Pydantic/JSON errors
omit input values; SDK diagnostics are bounded and redact recognizable credentials
and named secret environment values.

## Verification contract

Reports use `synapsy.verify.v1` and contain validity, severity counts, findings,
metrics, source, inventory and check statuses. Findings contain severity, code,
category, message, path, JSON pointer, optional source line and suggested fix.
Independent document failures accumulate. Checks requiring malformed documents
are blocked; reports do not imply skipped checks passed.

Implemented checks cover:

1. Strict finite JSON, duplicate keys, local POSIX paths, symlinks, distinct role
   documents, legal references, schemas, known/required extensions and identity.
2. Names and taglines: the SDK has no name maximum (60 is advisory); tagline is
   optional but, when present, must be trimmed, single-line, 1–80 Unicode characters.
3. Logical DAG references, cycles and duplicate IDs; conflicting needs/edges;
   physical graph references; block/implementation conflicts. Workflow motifs are
   checked with the SDK's expansion rules: exact catalog reference and digest, one
   binding per slot, known and singly-bound steps, registered agents, per-flow agent
   counts and options (choice cases, fallback pairs, child-round limits), motif step
   `run.with` mappings, explicit-mode roles and generated edges, and no step that is
   also an `mn.blocks` instance. Motif edges (and the compiler's implicit step order
   when no dependencies are authored) join the topology and ancestor checks.
   Handler motifs in `dependencies.motifs` must match the catalog, and every
   worker `with.motifs` selection must be pinned there.
4. Workers against frozen SDK defaults, selected agents, inherited stereotypes,
   required inputs, registered runners, `python_placements` and names the SDK has renamed.
   A Docker worker's Dockerfile must exist, handler and hook modules must be in a payload
   folder that a worker receives, and npm packages need a worker that can carry them.
   Dynamic workflows: mode, `apply_at`, templates, regions, mutable edges and finite limits;
   auto-fix: actions, steps, templates, substitutes and limits. Access: sandbox policies
   against the SDK schema and its host rules, and WebAssembly grants, WIT skills, public
   skills and package exports against the declared dependencies.
5. Dependencies against catalog distribution identities, version constraints and
   duplicate declarations; `mn-motifs` worker references against the agent catalog
   and its API versions. Agent templates must not be declared as dependencies. `mn-sdk`
   extras must exist and must not be combined with earlier SDK package names. A public
   skill outside the SDK whitelist, or at another commit, is a warning, and so is such a
   name in `dynamic_skills.allow`. Dynamic skills need a Wasm step with the
   `agent-skills.load` grant; the grant without the setting is an error. With `mn.airgap`
   enabled, every skill must work without the internet once installed. The SDK's
   `skills-air-gapped.json` decides for MirrorNeuron skills, and the record for the others.
6. Block schemas, hook/adapter slots, graph bindings, ancestor references, deadlines,
   publication projections, default-implementation dependencies and investigation
   limits. Dependencies come from one table (`wiring.py`): the `blueprint-blocks` extra of
   `mn-sdk`, and per block family the skill or SDK extra its default implementation needs
   unless a capability adapter replaces it, in the dependencies field the SDK reads. The
   SDK enforces these rules in code and does not yet publish them as block catalog data; the
   table mirrors
   `mn_sdk/blueprints/block_requirements.py`. The planner receives each block's
   requirements from the same table.
7. Output artifact IDs/paths, primary consistency, optionality and embedded schemas,
   including unresolved/nonlocal references.
8. Python syntax without execution, referenced assets/hooks, hook definitions,
   public SDK import boundaries, obvious stubs, credential patterns and explicit
   sandbox documentation for shell/dynamic-code payloads.
9. Policies in `payloads/config/policies/<name>/`. The rules are those of the
   `mn-motifs.policy_step` component: the catalog's file when a local checkout supplies it,
   otherwise `data/policy_step.wasm`. It runs in Wasmtime without imports and with memory and
   fuel limits, on the two JSON documents only. Also checked: a step's policy exists and its
   worker has the component, and the policy ends before the step's timeout. A policy no step
   follows, a step that names none and an operation that no payload names are warnings.
10. Named model configuration, README/SPEC/test presence, file layout and code counts.

The static scanner never imports blueprint code or contacts providers. Presence of
tests is not execution of tests. General semantic correctness, exhaustive security
analysis and all possible future runtime capabilities are outside static checking.

Package scans are bounded to 10,000 files. Individual JSON/text reads, plan data
and model responses are bounded to 4 MiB; prompt assets follow the SDK's 256 KiB
limit. Generated text is bounded to 64 MiB total. Development directories are
excluded. Uninspectable text produces a warning, failing strict verification.

`--compile` calls the selected Python's public SDK reader, configuration resolver
and compiler in a subprocess with a deadline and disabled bytecode writes.
StepSpec code can execute, so this is explicit and requires trusted code. The SDK
invokes its native `mn-sdk` binary (beside the Python, on `PATH`, or `MN_SDK_BIN`).
SDK errors without located issues are reported with a redacted message. It does
not submit or prepare runtime jobs. Static errors block compilation. A successful
compiled fingerprint is recorded.

`--prepare` calls the SDK's `prepare_blueprint` the same way, writing the prepared
bundle to a temporary directory that is discarded; the blueprint folder is not
modified. Its check (`sdk_prepare`) records the prepared fingerprint, node and edge
counts and declared packages. Preparation compiles, stages motif and WIT
components and stages dependencies; it can fetch declared remote WIT components
through the SDK's resolver, so like compilation it is explicit and needs trusted
code. Skill sources come from the catalog's single local `mn-skills` checkout, if
any, else an empty directory. Both steps receive `MN_MOTIFS_ROOT` from the catalog's
single local `mn-motifs` checkout when the environment does not set it. Neither
submits a job. Live service, model, hardware and domain-quality qualification
remain explicitly unperformed.

## Tests and distribution

Default tests are deterministic/offline: valid and malformed packages, catalog
changes, model protocols, bounded repair, reference preservation, updates, file safety,
secret redaction and CLI outputs. Golden replay cases (`tests/golden`) feed recorded
replies for each composition stage, including repairs, through to a created,
strictly verified package and compare it with a committed snapshot; the replies
are synthetic, not captured from a provider. `SYNAPSY_TEST_RUNTIME_PYTHON` enables
installed-SDK tests that compile output, exercise real reusable blocks with
synthetic capabilities and durable replay, and compile and prepare every golden
case. They launch no runtime job.

The root pyproject builds wheel and sdist artifacts. Test the wheel in a clean
environment using bundled data as well as configured catalogs. Package publication
and live workflow execution are separate actions. Keep this spec and README aligned
with observable behavior; do not claim runtime qualification from static checks.
