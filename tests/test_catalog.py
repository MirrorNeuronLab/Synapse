import hashlib
import json
from pathlib import Path

import pytest

from synapsy.catalog import discover_blueprints, discover_motifs, load_catalog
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


GRAPH = {
    "steps": [
        {"slot": "work", "flow": "agent", "after": []},
        {"slot": "publish", "flow": "parallel", "after": ["work"]},
    ]
}


def digest_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def motif_catalog(
    root: Path, definition: dict, *, digest: str | None = None, graph: dict | None = None
) -> None:
    write(root / "agents/future/agent.json", definition)
    write(root / "graphs/pair.json", graph or GRAPH)
    (root / "components").mkdir(parents=True, exist_ok=True)
    (root / "components/branch.wasm").write_bytes(b"\0asm\x0d\0\x01\0")
    write(
        root / "index.json",
        {
            "schema_version": "mn-motifs.index.v1",
            "motifs": [
                {
                    "uses": "mn-motifs.future@2",
                    "kind": "agent",
                    "path": "agents/future/agent.json",
                    "sha256": digest or digest_of(root / "agents/future/agent.json"),
                },
                {
                    "uses": "mn-motifs.pair@1",
                    "kind": "workflow",
                    "path": "graphs/pair.json",
                    "sha256": digest_of(root / "graphs/pair.json"),
                },
                {
                    "uses": "mn-motifs.branch@1",
                    "kind": "handler",
                    "path": "components/branch.wasm",
                    "sha256": digest_of(root / "components/branch.wasm"),
                },
                {"uses": "mn-motifs.later@1", "kind": "future_kind", "path": "x", "sha256": "0"},
            ],
        },
    )


def test_agents_and_motifs_are_discovered_from_the_mn_motifs_index(tmp_path):
    root = tmp_path / "mn-motifs"
    motif_catalog(root, {"agent_id": "mn-motifs.future", "version": 2, "description": "Novel"})
    entries = {entry.id: entry for entry in discover_motifs(root)}
    assert set(entries) == {"mn-motifs.future", "mn-motifs.pair", "mn-motifs.branch"}
    agent, pair, branch = (entries["mn-motifs." + name] for name in ("future", "pair", "branch"))
    assert (agent.id, agent.version, agent.distribution) == ("mn-motifs.future", "2", "")
    assert agent.metadata["version"] == 2
    assert (pair.metadata["motif_kind"], pair.metadata["graph"]) == ("workflow", GRAPH)
    assert "work (agent) -> publish (parallel)" in pair.description
    assert (branch.metadata["motif_kind"], branch.metadata["uses"]) == (
        "handler",
        "mn-motifs.branch@1",
    )
    catalog = load_catalog(tmp_path)
    assert catalog.find("agent", "mn-motifs.future") == agent
    assert catalog.find("motif", "mn-motifs.pair") == pair


@pytest.mark.parametrize(
    "graph",
    [
        {"steps": []},
        {"steps": [{"slot": "a", "flow": "teleport", "after": []}]},
        {"steps": [{"slot": "a", "flow": "agent", "after": ["missing"]}]},
        {"steps": [{"slot": "a", "flow": "agent", "after": []}], "explicit": "loop"},
    ],
)
def test_malformed_workflow_motif_is_rejected(tmp_path, graph):
    motif_catalog(tmp_path, {"agent_id": "mn-motifs.future", "version": 2}, graph=graph)
    with pytest.raises(SynapsyError, match="motif"):
        discover_motifs(tmp_path)


def test_agent_template_must_match_its_index_pin(tmp_path):
    root = tmp_path / "mn-motifs"
    motif_catalog(root, {"agent_id": "mn-motifs.future", "version": 2}, digest="0" * 64)
    with pytest.raises(SynapsyError, match="digest"):
        discover_motifs(root)
    motif_catalog(root, {"agent_id": "mn-motifs.other", "version": 2})
    with pytest.raises(SynapsyError, match="identity"):
        discover_motifs(root)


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
        "runs_in": "wasm-rust",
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
            " module='mn_sdk.blocks', version='2.0.0', extras=('web',))}\n"
        ),
        "mn_sdk/contracts/dependencies/__init__.py": "",
        "mn_sdk/contracts/dependencies/packages.py": "_SDK_FEATURES = ('wasm',)\n",
        "mn_sdk/contracts/public_skills.json": json.dumps(
            {
                "version": 1,
                "reviewed": "2026-01-01",
                "skills": [
                    {
                        "dependency": {
                            "type": "agent_skill",
                            "source": "github",
                            "name": "careful-review",
                            "repo": "example/skills",
                            "ref": "a" * 40,
                        },
                        "category": "code",
                        "use": "Review a change carefully.",
                        "license": "MIT",
                        "requires": [],
                    }
                ],
            }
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
    # New blueprints declare the one SDK package; its extras select components and features.
    sdk = catalog.find("package", "mn-sdk")
    assert (sdk.version, sdk.metadata["extras"]) == ("0.9.0", ["blueprint-blocks", "wasm", "web"])
    assert sdk.metadata["components"] == {"blueprint-blocks": "mn_sdk.blocks"}
    # Earlier names stay known, for existing blueprints only.
    for name in ("mirrorneuron-python-sdk", "mn-blueprint-blocks"):
        assert catalog.find("package", name).metadata["superseded_by"] == "mn-sdk"
        assert name not in {entry.id for entry in catalog.current}
    [skill] = catalog.of_kind("public_skill")
    assert (skill.id, skill.version) == ("careful-review", "a" * 40)
    assert catalog.find("block", "mn.blocks.future@1")
    # A configured SDK may name the repository or its python/ project.
    write(tmp_path / "catalog.json", {"sdk": "mn-sdk"})
    assert load_catalog(tmp_path, tmp_path / "catalog.json").sdk_root == root


def test_non_sdk_folder_is_rejected(tmp_path):
    (tmp_path / "mn-sdk").mkdir()
    with pytest.raises(SynapsyError, match="mn-sdk checkout"):
        load_catalog(tmp_path)


def test_ranking_matches_meaning_without_padding(catalog):
    from synapsy.catalog import terms

    assert terms("Processing processed processes workers studies approval") == {
        "process",
        "worker",
        "study",
        "approv",
    }
    [best, *_] = catalog.rank("Convert uploaded PDF documents to Markdown", "skill")
    assert best.id == "mirrorneuron-docs-to-markdown-skill"
    assert catalog.rank("fork join with parallel specialists", "motif")[0].id == (
        "mn-motifs.fan_out_join"
    )
    assert catalog.rank("approve a risky change", "block")[0].id == "mn.blocks.approval_gate@1"
    assert catalog.rank("qwertyuiop", "skill") == []
    ranked = catalog.rank("report", "skill", limit=50)
    assert ranked and all(
        "report"
        in " ".join(
            [entry.id, entry.description, str(entry.metadata.get("documentation", ""))]
        ).lower()
        for entry in ranked
    )


def skill_checkout(tmp_path, release_list=None):
    """Three skills whose source carries no release number, and one that states its own."""
    for name in ("listed", "waiting", "unknown"):
        folder = tmp_path / f"mn-skills/{name}_skill"
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(
            f'[project]\nname="mn-{name}-skill"\ndynamic=["version"]\n'
            '[tool.setuptools_scm]\nroot=".."\nfallback_version="0.0.0"\n'
        )
    folder = tmp_path / "mn-skills/ahead_skill"
    folder.mkdir()
    (folder / "pyproject.toml").write_text('[project]\nname="mn-ahead-skill"\nversion="2.0.0"\n')
    if release_list is not None:
        path = tmp_path / "mn-deploy/package-index/python-packages.toml"
        path.parent.mkdir(parents=True)
        path.write_text(release_list)
    return load_catalog(tmp_path)


def test_skill_versions_come_from_the_release_list(tmp_path):
    releases = {"mn-listed-skill": "1.3.71", "mn_ahead_skill": "1.9.0", "mn-waiting-skill": "0.0.0"}
    catalog = skill_checkout(
        tmp_path,
        "".join(f'[[packages]]\nname="{n}"\nversion="{v}"\n' for n, v in releases.items()),
    )
    versions = {entry.id: entry.version for entry in catalog.of_kind("skill")}
    # The source of "ahead" already says 2.0.0, but only 1.9.0 can be installed.
    assert versions == {
        "mn-listed-skill": "1.3.71",
        "mn-ahead-skill": "1.9.0",
        "mn-waiting-skill": "",
        "mn-unknown-skill": "",
    }
    offered = {entry.id for entry in catalog.current if entry.kind == "skill"}
    assert offered == {"mn-listed-skill", "mn-ahead-skill"}


def test_a_skill_without_a_known_release_is_not_offered(tmp_path):
    catalog = skill_checkout(tmp_path)
    offered = {entry.id: entry.version for entry in catalog.current if entry.kind == "skill"}
    assert offered == {"mn-ahead-skill": "2.0.0"}


@pytest.mark.parametrize("text", ["[[packages]", '[[packages]]\nname="mn-listed-skill"\n'])
def test_a_broken_release_list_is_refused(tmp_path, text):
    with pytest.raises(SynapsyError, match="Invalid release list"):
        skill_checkout(tmp_path, text)
