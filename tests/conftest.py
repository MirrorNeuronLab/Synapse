from __future__ import annotations

import json
from pathlib import Path

import pytest

from synapsy.catalog import load_catalog
from synapsy.create import assemble, offline_plan
from synapsy.schemas import SchemaBundle


@pytest.fixture
def catalog(tmp_path):
    # An empty explicit workspace tests a standalone install, never sibling code.
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return load_catalog(workspace)


@pytest.fixture
def schemas():
    return SchemaBundle()


@pytest.fixture
def plan(catalog):
    return offline_plan(
        "Assess supplied incident evidence",
        catalog,
        identifier="incident_review",
        name="Incident Review",
    )


@pytest.fixture
def blueprint(tmp_path, plan):
    root = tmp_path / "blueprint"
    root.mkdir()
    assemble(plan, root)
    return root


def edit_json(root: Path, path: str, update):
    target = root / path
    value = json.loads(target.read_text())
    update(value)
    target.write_text(json.dumps(value, ensure_ascii=False))


def draft_for(plan, catalog, **identity):
    """A valid stage-1 draft whose topology matches a plan's steps and implementations."""
    from synapsy.models import CompositionDraft

    blocks = plan.extensions.get("mn.blocks")
    block_steps = blocks.document.get("steps", {}) if blocks else {}
    motif_steps = {}
    motifs = []
    selections = []

    def select(kind, identifier, reason):
        entry = catalog.find(kind, identifier)
        if not any(item["id"] == entry.id and item["kind"] == kind for item in selections):
            selections.append(
                {"kind": kind, "id": entry.id, "version": entry.version, "reason": reason}
            )
        return entry

    for instance in plan.workflow.get("motifs", []):
        entry = select("motif", instance["uses"].rpartition("@")[0], "Reusable topology")
        slots = {slot: binding["step"] for slot, binding in instance["bindings"].items()}
        motifs.append({"uses": entry.metadata["uses"], "slots": slots})
        motif_steps.update({step: entry.metadata["uses"] for step in slots.values()})
    steps = []
    for step in plan.workflow["steps"]:
        if step["id"] in block_steps:
            uses = select("block", block_steps[step["id"]]["uses"], "Stock block").id
            implementation = "block"
        elif step["id"] in motif_steps:
            uses, implementation = motif_steps[step["id"]], "motif"
        else:
            uses, implementation = None, "handler"
        steps.append(
            {
                "id": step["id"],
                "needs": step.get("needs", []),
                "purpose": f"Run {step['id']}",
                "implementation": implementation,
                "uses": uses,
            }
        )
    for record in plan.dependencies.get("packages", []):
        select("package", record["name"], "SDK distribution")
    worker = plan.execution.get("defaults", {}).get("worker", {}).get("uses")
    if worker:
        select("agent", worker.rpartition("@")[0], "Worker template")
    return CompositionDraft(
        brief=plan.description,
        problem={
            "summary": plan.description,
            "inputs": ["case"],
            "outputs": ["result"],
            "needs_model": True,
            "needs_code": False,
        },
        selections=selections,
        topology={"steps": steps, "motifs": motifs},
        **identity,
    )
