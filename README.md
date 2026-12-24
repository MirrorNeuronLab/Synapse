# Synapsy

`synapsy` turns a problem description into a MirrorNeuron blueprint, and checks any
blueprint before you run it. It reuses existing motifs, skills and blocks. It never
runs or schedules a workflow.

## Let your agent use it

Paste this into Claude Code, the Code tab of the Claude desktop app, or Codex:

```text
Read https://github.com/MirrorNeuronLab/Synapse/blob/main/INSTALL.md, install Synapsy, then help me create my first MirrorNeuron workflow.
```

Your agent needs access to this repository. It designs the workflow with its own model,
so you need no provider key. To set it up by hand:

```sh
uv tool install 'git+https://github.com/MirrorNeuronLab/Synapse'
synapsy setup
```

`setup` adds one skill, in `~/.claude/skills/synapsy` and `~/.agents/skills/synapsy`. It
never replaces a copy you edited. Then use `/synapsy` in Claude or `$synapsy` in Codex, or
just ask for a MirrorNeuron workflow.

Behind the scenes the agent works in a session folder and submits a draft, then a plan:

```sh
synapsy agent start 'Review incident evidence and publish a report' -o ./incident_review
synapsy agent submit ./incident_review.synapsy-session
```

Each submission gets the same checks as `create`. Exit code 1 lists what to correct. The
blueprint is written only when the plan passes.

## Create without an agent

For scripts and CI, install with Python 3.12 or newer and name a
[model configuration](examples/models/compatible.json):

```sh
python -m pip install .
synapsy create 'Assess supplied evidence' --model-config ./models.json -o ./review
```

Set the environment variable that the configuration names in `apiKeyEnv` first. Existing
output paths are never overwritten.

| Option                         | Effect                                                             |
| ------------------------------ | ------------------------------------------------------------------ |
| `--plan-only`                  | Save the draft for review; continue later with `--plan`            |
| `--dynamic` / `--no-dynamic`   | Require or forbid steps added during a run, within declared limits |
| `--auto-fix` / `--no-auto-fix` | Require or forbid an advisor model that repairs failed steps       |
| `--allow-skill NAME`           | Allow one public Agent Skill from the SDK's whitelist; repeatable  |
| `--offline`                    | Write the built-in assessment workflow without a model call        |
| `--template PATH`              | Copy a reference blueprint under a new identity                    |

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
