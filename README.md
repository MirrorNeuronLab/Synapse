# Synapsy

`synapsy` turns a problem description into a MirrorNeuron blueprint, updates an existing
one, and checks any blueprint before you run it. It reuses existing motifs, skills and
blocks. It never runs or schedules a workflow.

## Let your agent use it

Synapse is an optional extension of the MirrorNeuron runtime. Add it once, and save the skill for
Claude and Codex:

```sh
mn extension add synapse
mn synapse skill --install
```

Then use `/synapsy` in Claude or `$synapsy` in Codex, or just ask for a MirrorNeuron workflow.
Your agent designs it with its own model, so you need no provider key and no copy of this
repository. Behind the scenes it submits a draft, then a plan:

```sh
mn synapse start 'Review incident evidence and publish a report' --id incident_review
mn synapse submit ./incident_review.synapse-session
```

Each submission gets the same checks as `create`. Exit code 1 lists what to correct. When the plan
passes, the blueprint joins the runtime's custom blueprints. The
[CLI reference](https://github.com/MirrorNeuronLab/mn-docs/blob/main/cli.md#extensions-and-synapse)
has every command.

The rest of this page describes the standalone `synapsy` command, for development and CI. It
needs no runtime:

```sh
uv tool install 'git+https://github.com/MirrorNeuronLab/Synapse'
```

## Update an existing blueprint

Name the folder and say what to change. Synapsy can add catalog skills, blocks and motifs,
add or remove steps, and edit code, prompts and configuration.

**With your agent.** Ask for it, or use `mn synapse update ID 'CHANGE'` for a blueprint in the
runtime. For a folder, the agent runs these commands. `agent update` starts a session with a copy of the blueprint.
The first submit checks the agent's draft. The second checks the edited copy and applies it:

```sh
synapsy agent update ./review 'Also list the main risks'
synapsy agent submit ./review.synapsy-session
synapsy agent submit ./review.synapsy-session
```

**With a configured model.** For scripts and CI, one command does it all. It needs a
[model configuration](examples/models/compatible.json):

```sh
synapsy update ./review 'Also list the main risks' --model-config ./models.json
```

Both ways check the whole result first, then write only the files that changed. If a check
fails, or the blueprint changed in the meantime, nothing is written.

| To                                     | Add                                                           |
| -------------------------------------- | ------------------------------------------------------------- |
| Keep the original, write a new folder  | `-o ./review_v2` to `update` or `agent update`                |
| Review the plan before anything changes | `--plan-only -o ./risks.draft.json` to `update`              |
| Refuse a result that has warnings      | `--strict` to `update` or `agent update`                      |
| Improve a policy from earlier runs     | `--evidence ./request.json` to `update` or `agent update`     |
| Check with the installed SDK too       | `--compile --prepare --python PATH` to `update` or `agent submit` |

The [update reference](docs/reference.md#update-an-existing-blueprint) covers the results,
every option, undoing an update and what to do when one fails.

## Create without an agent

For scripts and CI, install with Python 3.12 or newer and name a
[model configuration](examples/models/compatible.json):

```sh
python -m pip install .
synapsy create 'Assess supplied evidence' --model-config ./models.json -o ./review
```

Set the environment variable that the configuration names in `apiKeyEnv` first. `create` never
overwrites an existing path.

| Option                         | Effect                                                             |
| ------------------------------ | ------------------------------------------------------------------ |
| `--plan-only`                  | Save the draft for review; continue later with `--plan`            |
| `--dynamic` / `--no-dynamic`   | Require or forbid steps added during a run, within declared limits |
| `--auto-fix` / `--no-auto-fix` | Require or forbid an advisor model that repairs failed steps       |
| `--allow-skill NAME`           | Allow one public Agent Skill from the SDK's whitelist; repeatable  |
| `--offline`                    | Write the built-in assessment workflow without a model call        |
| `--template PATH`              | Copy a reference blueprint under a new identity                    |

## Use it in your runtime

If the `mn` command is installed, `create`, `update` and `agent submit` add the finished
blueprint to the runtime's custom blueprints. It then appears in `mn blueprint list` and in
the web interface, marked Custom. No job is started.

```sh
synapsy create 'Assess supplied evidence' --offline -o ./review --no-import   # files only
```

If the import fails, the blueprint is still written, the command still succeeds, and Synapsy
prints the reason with the `mn blueprint import` command that tries again.

## Verify a blueprint

```sh
synapsy verify ./review
synapsy verify ./review --strict --format json --report ./verification.json
```

Verification is offline and never runs blueprint code. Each finding has a severity, a
rule code, a location and a fix. Add `--compile --prepare --python <runtime-python>` to
use the installed SDK compiler too. That can execute blueprint code, so use it only for
code you trust.

| Exit code | Meaning                                                 |
| --------- | ------------------------------------------------------- |
| `0`       | Passed the selected checks                              |
| `1`       | Verification failed, or `--strict` found warnings       |
| `2`       | Argument, configuration, catalog, provider or I/O error |

A pass does not prove that the results are correct or that a live run succeeds. Review
the generated code and test its behaviour before live use.

## Find components

```sh
synapsy catalog --kind skill --search 'evidence document review'
```

The package bundles a versioned reference catalog. Add `--workspace ..` to read the
sibling checkouts instead.

## Develop

```sh
python -m pip install -e '.[dev]'
python -m pytest
ruff check src tests scripts
```

Tests are offline. Read [AGENTS.md](AGENTS.md) before you change prompts, plans or the
golden cases.

| Read                                    | For                                         |
| --------------------------------------- | ------------------------------------------- |
| [INSTALL.md](INSTALL.md)                | The steps an agent follows                  |
| [Detailed reference](docs/reference.md) | Drafts, models, checks and catalogs         |
| [SPEC.md](SPEC.md)                      | Contracts and limits                        |
| [Golden cases](tests/golden/README.md)  | Recorded replies and how to regenerate them |
