# mn-orchastrator

Python orchestrator package for Synapse.

This package discovers local MirrorNeuron catalogs, turns a problem brief into a composition plan, recommends reference blueprints, and validates that selected agents, skills, and references exist.

The distribution name intentionally follows the requested spelling: `mn-orchastrator`. Import it as `mn_orchastrator`.

## Quick Start

```bash
PYTHONPATH=src .venv/bin/python -m mn_orchastrator.cli compose \
  "Build a support triage workflow that reads tickets, ranks escalation risk, and writes a report." \
  --workspace-root ../..
```

## Status

This is an offline, deterministic first implementation. It does not call LLM providers, write generated blueprints, or run MirrorNeuron workflows.
