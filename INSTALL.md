# Install Synapsy for your agent

These steps are written for a coding agent (Claude Code, the Code tab of the Claude desktop
app, Codex) that a user asked to install Synapsy. They also work by hand.

Synapsy turns a description into a checked MirrorNeuron workflow, and updates existing ones.
Your agent's own model writes it, so no extra model key is needed.

## 1. Install the command

It needs Python 3.12 or newer. With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install 'git+https://github.com/MirrorNeuronLab/Synapse'
```

Without uv, use `pipx install` with the same address. Do not use `sudo`. If neither tool is
installed, ask the user which one they want.

Check it:

```sh
synapsy --version
```

If the shell cannot find it, run `uv tool update-shell` and open a new terminal.

## 2. Add the skill

```sh
synapsy setup
```

This writes one skill folder for each agent and nothing else:

| Agent | Folder | Use it with |
| --- | --- | --- |
| Claude Code and the Claude desktop app's Code tab | `~/.claude/skills/synapsy` | `/synapsy` |
| Codex and other agents that read `~/.agents/skills` | `~/.agents/skills/synapsy` | `$synapsy` |

Choose one with `--agent claude` or `--agent codex`. Setup never replaces a folder it did not
create or a copy the user edited. `synapsy setup --check` reports the state without changes.

Start a new session if the skill does not appear.

## 3. Choose a first workflow

Ask the user which one to create, then follow the skill:

1. **Describe my own.** They say what goes in and what should come out.
2. **Review documents.** Read a folder of files and publish a report that cites its evidence.
3. **Research a question.** Gather public sources, compare them and flag weak evidence.
4. **Watch for changes.** Check a source on a schedule and report what changed.
5. **Change a workflow they have.** They name its folder and say what should be different. See
   [Update an existing blueprint](README.md#update-an-existing-blueprint).

Synapsy writes the blueprint and, if the `mn` command is installed, adds a copy to the
MirrorNeuron runtime's custom blueprints. `--no-import` leaves the runtime alone. Synapsy
never starts a workflow.

## Upgrade or remove Synapsy

```sh
uv tool upgrade synapsy && synapsy setup
```

To remove it, run `uv tool uninstall synapsy` and delete the two skill folders above.
