# Add Synapse to your runtime

Synapse turns a description into a checked MirrorNeuron workflow, and updates existing ones.
Your agent's own model writes it, so no extra model key is needed.

Synapse is an optional extension of the MirrorNeuron runtime. The runtime installer does not
include it. Add it the first time someone wants to create or change a workflow:

```sh
mn extension add synapse
mn synapse skill --install
```

The first command installs a pinned version inside the runtime. The second writes one skill folder
for each agent and nothing else:

| Agent | Folder | Use it with |
| --- | --- | --- |
| Claude Code and the Claude desktop app's Code tab | `~/.claude/skills/synapsy` | `/synapsy` |
| Codex and other agents that read `~/.agents/skills` | `~/.agents/skills/synapsy` | `$synapsy` |

It never replaces a folder it did not create or a copy the user edited. Start a new session if the
skill does not appear.

## Choose a first workflow

Ask the user which one to create, then follow the skill:

1. **Describe my own.** They say what goes in and what should come out.
2. **Review documents.** Read a folder of files and publish a report that cites its evidence.
3. **Research a question.** Gather public sources, compare them and flag weak evidence.
4. **Watch for changes.** Check a source on a schedule and report what changed.
5. **Change a workflow they have.** They name its ID and say what should be different.

Synapse adds the finished blueprint to the runtime's custom blueprints. It never starts a workflow.

## Update or remove Synapse

`mn extension add synapse` also moves an older copy to the version that the runtime expects.
`mn extension remove synapse` removes it. The blueprints it made stay.

## The standalone command

Developers of Synapse can use the `synapsy` command without a runtime. It needs Python 3.12 or
newer:

```sh
uv tool install 'git+https://github.com/MirrorNeuronLab/Synapse'
synapsy --version
```

See [README.md](README.md) for its commands. `uv tool uninstall synapsy` removes it.
