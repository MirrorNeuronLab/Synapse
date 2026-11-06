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
