from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from synapsy.catalog import load_catalog
from synapsy.create import assemble, offline_plan
from synapsy.schemas import SchemaBundle

ADDED = {"blueprint_id": "incident_review", "origin": "custom", "replaced": False}


@pytest.fixture(autouse=True)
def no_installed_runtime(tmp_path_factory, monkeypatch):
    """Hide this machine's `mn`, also from subprocesses: it talks to a live runtime."""
    for name in [name for name in os.environ if name.startswith("MN_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("MN_HOME", str(tmp_path_factory.mktemp("no-runtime")))
    folders = os.environ.get("PATH", "").split(os.pathsep)
    kept = [folder for folder in folders if not shutil.which("mn", path=folder or ".")]
    monkeypatch.setenv("PATH", os.pathsep.join(kept))


@pytest.fixture
def fake_mn(tmp_path):
    """Install an `mn` in the isolated home that records its call and gives a set reply."""
    folder = Path(os.environ["MN_HOME"]) / "bin"
    folder.mkdir()
    record = tmp_path / "calls.jsonl"

    def install(reply=None, *, code=0, stderr="", before=""):
        stdout = json.dumps(reply) if reply is not None else ""
        command = folder / "mn"
        command.write_text(
            f"#!{sys.executable}\n"
            "import json, sys, time, zipfile\n"
            f"{before}\n"
            "names = sorted(zipfile.ZipFile(sys.argv[3]).namelist())\n"
            f"open({str(record)!r}, 'a').write(json.dumps([sys.argv[1:], names]) + '\\n')\n"
            f"sys.stdout.write({stdout!r}); sys.stderr.write({stderr!r}); sys.exit({code})\n"
        )
        command.chmod(0o755)

    def calls():
        lines = record.read_text().splitlines() if record.exists() else []
        return [json.loads(line) for line in lines]

    install.calls = calls
    install({"ok": True, "data": ADDED})
    return install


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
