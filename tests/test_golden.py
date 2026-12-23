"""Golden replay: recorded model replies per stage -> draft -> plan -> verified package.

Each folder in tests/golden holds case.json and numbered replies named by stage
(NN-draft.txt, NN-plan.txt), replayed in order. The replies are synthetic, written
in the shapes models return (fenced, prose-wrapped, needing repair); they are not
captured from a live provider. expected.json snapshots what Synapsy did with them.
Set SYNAPSY_UPDATE_GOLDEN=1 to rewrite the snapshots after an intended change.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest

from synapsy.create import compose_draft, create_blueprint, fill_draft
from synapsy.models import AuthoringOptions

GOLDEN = Path(__file__).parent / "golden"
CASES = sorted(path.name for path in GOLDEN.iterdir() if (path / "case.json").is_file())
METRICS = ("logical_steps", "entry_steps", "terminal_steps", "motif_bound_steps", "files")


class Replay:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def complete(self, messages, *, schema=None, name="document"):
        assert self.replies, "the composer asked for more replies than were recorded"
        self.requests.append(name)
        return self.replies.pop(0)


def replay(tmp_path, catalog, schemas, folder, **create_options):
    case = json.loads((folder / "case.json").read_text())
    recorded = sorted(folder.glob("[0-9][0-9]-*.txt"))
    client = Replay(path.read_text() for path in recorded)
    attempts, strict = case.get("attempts", 2), case.get("strict", False)
    draft = compose_draft(
        case["brief"],
        client,
        catalog,
        attempts=attempts,
        constraints=case.get("constraints"),
        options=AuthoringOptions(**case.get("options", {})),
    )
    plan = fill_draft(
        draft, client, catalog, schemas=schemas, attempts=attempts, strict=strict, scratch=tmp_path
    )
    output = tmp_path / "blueprint"
    report = create_blueprint(
        plan, output, catalog=catalog, schemas=schemas, strict=strict, draft=draft, **create_options
    )
    assert client.replies == [], "every recorded reply is consumed"
    assert client.requests == ["synapsy_" + path.stem.split("-", 1)[1] for path in recorded]
    return client, draft, plan, report, output


def snapshot(tmp_path, catalog, schemas, folder):
    client, draft, plan, report, output = replay(tmp_path, catalog, schemas, folder)
    files = {
        path.relative_to(output).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(output.rglob("*"))
        if path.is_file() and ".synapsy" not in path.relative_to(output).parts
    }
    return {
        "stages": client.requests,
        "summary": report.to_dict()["summary"],
        "checks": {key: report.checks[key] for key in sorted(report.checks)},
        "metrics": {key: report.metrics.get(key) for key in METRICS},
        "references": plan.references,
        "topology": [
            [step.id, step.implementation, step.uses, step.needs] for step in draft.topology.steps
        ],
        "files": files,
    }


@pytest.mark.parametrize("name", CASES)
def test_golden_replay(tmp_path, catalog, schemas, name):
    folder = GOLDEN / name
    actual = snapshot(tmp_path, catalog, schemas, folder)
    expected_path = folder / "expected.json"
    if os.environ.get("SYNAPSY_UPDATE_GOLDEN") == "1":
        expected_path.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n")
    assert expected_path.is_file(), "run with SYNAPSY_UPDATE_GOLDEN=1 to record the snapshot"
    assert actual == json.loads(expected_path.read_text())


def test_golden_cases_cover_repair_and_reply_shapes():
    assert {"blocks_assessment", "dynamic_search", "motif_fan_out", "repair_strict"} <= set(CASES)
    stages = [path.name for path in sorted((GOLDEN / "repair_strict").glob("[0-9]*.txt"))]
    assert stages == ["01-draft.txt", "02-draft.txt", "03-plan.txt", "04-plan.txt"]


@pytest.mark.integration
@pytest.mark.parametrize("name", CASES)
def test_golden_cases_compile_and_prepare_with_the_sdk(tmp_path, catalog, schemas, name):
    """Opt-in: the installed SDK compiles and prepares each replayed package; no job is run."""
    python = os.environ.get("SYNAPSY_TEST_RUNTIME_PYTHON")
    if not python:
        pytest.skip("Set SYNAPSY_TEST_RUNTIME_PYTHON to opt into local SDK qualification")
    motifs = Path(
        os.environ.get("MN_MOTIFS_ROOT") or Path(__file__).resolve().parents[2] / "mn-motifs"
    )
    if not (motifs / "index.json").is_file():
        pytest.skip("Set MN_MOTIFS_ROOT to the mn-motifs catalog")
    catalog.motifs_root = motifs
    *_, report, _ = replay(
        tmp_path,
        catalog,
        schemas,
        GOLDEN / name,
        compile_sdk=True,
        prepare_sdk=True,
        runtime_python=python,
    )
    assert report.checks["sdk_compile"].startswith("passed"), report.to_dict()["findings"]
    assert report.checks["sdk_prepare"].startswith("passed"), report.to_dict()["findings"]
    assert report.metrics["prepared_nodes"] >= report.metrics["logical_steps"]
