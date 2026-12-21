import hashlib
import json
from pathlib import Path

import pytest

from synapsy.catalog import discover_agents, discover_blueprints, load_catalog
from synapsy.io import SynapsyError


def write(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def test_fresh_skill_discovery_without_a_hardcoded_list(tmp_path):
    skills = tmp_path / "mn-skills"
    package = skills / "future_skill"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        '[project]\nname="future-skill"\nversion="2.3.4"\ndescription="Novel capability"\n'
    )
    first = load_catalog(tmp_path)
    assert first.find("skill", "future-skill").version == "2.3.4"
    other = skills / "later_skill"
    other.mkdir()
    (other / "pyproject.toml").write_text('[project]\nname="later-skill"\nversion="1.0.0"\n')
    second = load_catalog(tmp_path)
    assert second.find("skill", "later-skill")
    assert first.fingerprint != second.fingerprint


def motif_catalog(root: Path, definition: dict, *, digest: str | None = None) -> None:
    write(root / "agents/future/agent.json", definition)
    content = (root / "agents/future/agent.json").read_bytes()
    write(
        root / "index.json",
        {
            "schema_version": "mn-motifs.index.v1",
            "motifs": [
                {
                    "uses": "mn-motifs.future@2",
                    "kind": "agent",
                    "path": "agents/future/agent.json",
                    "sha256": digest or hashlib.sha256(content).hexdigest(),
                },
                {"uses": "mn-motifs.branch@1", "kind": "handler", "path": "x", "sha256": "0"},
            ],
        },
    )


def test_agents_are_discovered_from_the_mn_motifs_index(tmp_path):
    root = tmp_path / "mn-motifs"
    motif_catalog(root, {"agent_id": "mn-motifs.future", "version": 2, "description": "Novel"})
    [entry] = discover_agents(root)
    assert (entry.id, entry.version, entry.distribution) == ("mn-motifs.future", "2", "")
    assert entry.metadata["version"] == 2
    assert load_catalog(tmp_path).find("agent", "mn-motifs.future") == entry


def test_agent_template_must_match_its_index_pin(tmp_path):
    root = tmp_path / "mn-motifs"
    motif_catalog(root, {"agent_id": "mn-motifs.future", "version": 2}, digest="0" * 64)
    with pytest.raises(SynapsyError, match="digest"):
        discover_agents(root)
    motif_catalog(root, {"agent_id": "mn-motifs.other", "version": 2})
    with pytest.raises(SynapsyError, match="identity"):
        discover_agents(root)


def test_wit_component_is_part_of_its_owning_skill(tmp_path):
    package = tmp_path / "mn-skills" / "example_skill"
    (package / "wasm").mkdir(parents=True)
    (package / "pyproject.toml").write_text('[project]\nname="mn-example-skill"\nversion="2.3.4"\n')
    (package / "wasm/Cargo.toml").write_text('[package]\nname="example_skill"\nversion="1.0.0"\n')
    catalog = load_catalog(tmp_path)
    [skill] = catalog.of_kind("skill")
    assert (skill.id, skill.version) == ("mn-example-skill", "2.3.4")
    assert catalog.find("skill", "example_skill") == skill
    assert skill.metadata["wit"] == {
        "name": "example_skill",
        "version": "1.0.0",
        "target": "wasm32-wasip3",
    }


def test_blueprint_index_is_authoritative(tmp_path, blueprint):
    root = blueprint.parent
    write(root / "index.json", [blueprint.name])
    assert len(discover_blueprints(root)) == 1
    write(root / "index.json", [blueprint.name, blueprint.name])
    with pytest.raises(SynapsyError, match="distinct"):
        discover_blueprints(root)


def test_explicit_missing_catalog_never_falls_back(tmp_path):
    config = tmp_path / "catalog.json"
    write(config, {"skills": ["missing"]})
    with pytest.raises(SynapsyError, match="does not exist"):
        load_catalog(tmp_path, config)


def test_additional_block_catalog_accepts_future_definitions(tmp_path):
    write(
        tmp_path / "blocks.json",
        [
            {
                "id": "mn.blocks.new_block@2",
                "summary": "A new capability",
                "config_schema": {"type": "object", "required": ["new_parameter"]},
                "required_hooks": ["perform"],
            }
        ],
    )
    write(tmp_path / "catalog.json", {"blocks": ["blocks.json"]})
    catalog = load_catalog(tmp_path, tmp_path / "catalog.json")
    assert catalog.find("block", "mn.blocks.new_block@2").metadata["required_hooks"] == ["perform"]


def test_duplicate_catalog_id_fails(tmp_path):
    write(tmp_path / "blocks.json", [{"id": "mn.blocks.domain_operation@1", "config_schema": {}}])
    write(tmp_path / "catalog.json", {"blocks": ["blocks.json"]})
    with pytest.raises(SynapsyError, match="Duplicate catalog"):
        load_catalog(tmp_path, tmp_path / "catalog.json")


def fake_sdk(workspace: Path) -> Path:
    """A minimal unified mn-sdk checkout exposing only its data-only catalogs."""
    root = workspace / "mn-sdk" / "python"
    (root / "pyproject.toml").parent.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname="mn-sdk"\nversion="0.9.0"\ndescription="Unified SDK"\n'
    )
    modules = {
        "mn_sdk/__init__.py": "",
        "mn_sdk/blocks/__init__.py": "",
        "mn_sdk/blocks/catalog.py": (
            "def catalog():\n"
            "    return [{'id': 'mn.blocks.future@1', 'summary': 'Future',"
            " 'config_schema': {'type': 'object'}}]\n"
        ),
        "mn_sdk/contracts/__init__.py": "",
        "mn_sdk/contracts/components/__init__.py": "",
        "mn_sdk/contracts/components/catalog.py": (
            "from types import SimpleNamespace as S\n"
            "SDK_COMPONENT_VERSION = '2.0.0'\n"
            "CATALOG = {'blueprint-blocks': S(distribution='mn-blueprint-blocks',"
            " module='mn_sdk.blocks', version='2.0.0')}\n"
        ),
    }
    for relative, text in modules.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text)
    return root


def test_unified_sdk_checkout_is_discovered(tmp_path):
    root = fake_sdk(tmp_path)
    catalog = load_catalog(tmp_path)
    assert catalog.sdk_root == root
    assert not any("SDK/blocks" in note for note in catalog.notes)
    sdk = catalog.find("package", "mirrorneuron-python-sdk")
    assert (sdk.version, sdk.metadata["modules"]) == ("2.0.0", ["mn_sdk"])
    assert catalog.find("package", "mn-blueprint-blocks").metadata["component"] == (
        "blueprint-blocks"
    )
    assert catalog.find("block", "mn.blocks.future@1")
    # A configured SDK may name the repository or its python/ project.
    write(tmp_path / "catalog.json", {"sdk": "mn-sdk"})
    assert load_catalog(tmp_path, tmp_path / "catalog.json").sdk_root == root


def test_non_sdk_folder_is_rejected(tmp_path):
    (tmp_path / "mn-sdk").mkdir()
    with pytest.raises(SynapsyError, match="mn-sdk checkout"):
        load_catalog(tmp_path)
