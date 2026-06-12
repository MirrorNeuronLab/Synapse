# Synapse

Synapse is the blueprint-composition layer for MirrorNeuron. It studies a
problem brief, selects reusable agents and skills, compares against existing
blueprints, and produces an inspectable composition plan.

## Quick Start

Try the offline orchestrator:

```bash
cd mn-orchastrator
PYTHONPATH=src .venv/bin/python -m mn_orchastrator.cli compose \
  "Build a support triage workflow that ranks escalation risk and writes a report." \
  --workspace-root ../..
```

Run package tests from each Python package folder:

```bash
.venv/bin/python -m pytest -q
```

## Details

- [MirrorNeuron Component Guide](../mn-docs/component-guide.md#synapse)
- [Synapse specification](SPEC.md)
- [Orchestrator README](mn-orchastrator/README.md)
- [MCP wrapper README](mn-orchastrator-mcp/README.md)

## Notes

- The package names intentionally use the requested spelling
  `mn-orchastrator` and `mn-orchastrator-mcp`.
- Current implementation is deterministic and offline. It does not run
  MirrorNeuron workflows or call LLM providers.
