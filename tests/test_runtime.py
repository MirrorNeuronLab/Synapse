"""A finished blueprint is offered to the runtime, and a failure there never costs the user it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synapsy import runtime
from synapsy.cli import app

from .conftest import ADDED, draft_for

runner = CliRunner()


def create(tmp_path, *options):
    output = tmp_path / "made"
    arguments = ["create", "Assess evidence", "--offline", "-o", str(output)]
    arguments += ["--workspace", str(tmp_path / "workspace"), *options]
    (tmp_path / "workspace").mkdir(exist_ok=True)
    return output, runner.invoke(app, arguments)


def test_the_real_mn_is_out_of_reach_of_every_test():
    assert runtime.find_mn() is None
    script = "from synapsy.runtime import find_mn; print(find_mn())"
    seen = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert seen.stdout.strip() == "None", seen.stderr


def test_create_adds_the_blueprint_to_the_runtime(tmp_path, fake_mn):
    output, result = create(tmp_path, "--format", "json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["runtime"] == {"status": "added", **ADDED}
    [[arguments, names]] = fake_mn.calls()
    assert arguments[:2] == ["blueprint", "import"] and arguments[-1] == "--json"
    assert not Path(arguments[2]).exists()
    assert "manifest.json" in names
    assert not [name for name in names if name.startswith(".synapsy")]
    assert (output / "manifest.json").is_file()


def test_people_read_what_happened(tmp_path, fake_mn):
    _, result = create(tmp_path)
    assert "Added to the runtime's custom blueprints: incident_review" in result.output


def test_no_runtime_and_no_import_are_quiet(tmp_path, fake_mn):
    _, result = create(tmp_path, "--no-import", "--format", "json")
    assert json.loads(result.stdout)["runtime"] == {"status": "skipped"}
    assert fake_mn.calls() == []
    (Path(os.environ["MN_HOME"]) / "bin/mn").unlink()
    other = tmp_path / "second"
    other.mkdir()
    _, result = create(other)
    assert result.exit_code == 0, result.output
    assert "the runtime" not in " ".join(result.output.split())


def test_plan_only_and_verify_never_import(tmp_path, fake_mn, blueprint):
    output = tmp_path / "plan.json"
    result = runner.invoke(
        app, ["create", "Assess evidence", "--offline", "--plan-only", "-o", str(output)]
    )
    assert result.exit_code == 0, result.output
    checked = runner.invoke(
        app, ["verify", str(blueprint), "--workspace", str(tmp_path / "workspace")]
    )
    assert checked.exit_code == 0, checked.output
    assert fake_mn.calls() == []


@pytest.mark.parametrize(
    ("reply", "stderr", "reason"),
    [
        (
            {
                "ok": False,
                "error": {"message": "The catalog already has it.", "hint": "Rename it."},
            },
            "",
            "The catalog already has it. Rename it.",
        ),
        (None, "\nerror: unrecognized subcommand 'import'\nusage", "unrecognized subcommand"),
        (None, "", "exited with code 3"),
    ],
)
def test_a_refused_import_keeps_the_blueprint(tmp_path, fake_mn, reply, stderr, reason):
    fake_mn(reply, code=3, stderr=stderr)
    output, result = create(tmp_path, "--format", "json")
    assert result.exit_code == 0, result.output
    outcome = json.loads(result.stdout)["runtime"]
    assert outcome["status"] == "failed" and reason in outcome["reason"]
    assert outcome["retry"] == f"mn blueprint import {output}"
    assert (output / "manifest.json").is_file()


def test_an_mn_that_hangs_is_stopped(monkeypatch, fake_mn, blueprint):
    fake_mn(before="time.sleep(60)")
    monkeypatch.setattr(runtime, "DEADLINE_SECONDS", 0.5)
    outcome = runtime.add_to_runtime(blueprint)
    assert outcome["status"] == "failed" and "did not answer" in outcome["reason"]


def test_the_archive_is_the_package_and_nothing_else(fake_mn, blueprint):
    for name in (".synapsy/previous/files/old.txt", "node_modules/x.js"):
        path = blueprint / name
        path.parent.mkdir(parents=True)
        path.write_text("x")
    assert runtime.add_to_runtime(blueprint)["status"] == "added"
    [[_, names]] = fake_mn.calls()
    assert not [name for name in names if "synapsy" in name or "node_modules" in name]


def test_descriptions_cover_every_outcome():
    added = {"status": "added", "blueprint_id": "b"}
    assert "Replaced in" in runtime.describe({**added, "origin": "custom", "replaced": True})[0]
    assert "already has" in runtime.describe({**added, "origin": "catalog"})[0]
    line, good = runtime.describe({"status": "failed", "reason": "No.", "retry": "mn x"})
    assert not good and line == "Not added to the runtime: No. Try again: mn x"
    assert runtime.describe({"status": "no_runtime"}) is None


@pytest.mark.parametrize("options", [[], ["--no-import"]], ids=["import", "no-import"])
def test_an_agent_session_imports_when_it_finishes(
    tmp_path, fake_mn, plan, catalog, monkeypatch, options
):
    monkeypatch.setattr("synapsy.agent.load_catalog", lambda *_: catalog)
    output, session = tmp_path / "made", tmp_path / "session"
    started = runner.invoke(
        app, ["agent", "start", "Assess", "-o", str(output), "--session", str(session), *options]
    )
    assert started.exit_code == 0, started.output
    draft = draft_for(plan, catalog)
    (session / "draft.json").write_text(draft.model_dump_json())
    accepted = runner.invoke(app, ["agent", "submit", str(session)])
    assert accepted.exit_code == 0, accepted.output
    assert "runtime" not in json.loads(accepted.stdout) and fake_mn.calls() == []
    (session / "plan.json").write_text(plan.model_dump_json())
    done = runner.invoke(app, ["agent", "submit", str(session)])
    assert done.exit_code == 0, done.output
    result = json.loads(done.stdout)
    assert result["status"] == "created"
    assert result["runtime"]["status"] == ("skipped" if options else "added")
    assert len(fake_mn.calls()) == (0 if options else 1)
