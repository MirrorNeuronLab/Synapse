"""Updating an existing blueprint: reviewed draft, edited copy, verified result, minimal writes."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from synapsy import cli
from synapsy.create import assemble
from synapsy.create.planning import package_plan
from synapsy.io import SynapsyError, json_text
from synapsy.models import BlueprintChange, UpdateDraft
from synapsy.update import (
    apply_change,
    compare,
    copy_package,
    current_topology,
    publication,
    publish_update,
    review_edits,
    review_update_draft,
    snapshot,
    update_draft_request,
)

from .conftest import edit_json
from .test_dynamics import dynamic_plan
from .test_motifs import motif_plan

runner = CliRunner()
PNG = b"\x89PNG\r\n\x1a\n\x00\xff\xfe"
PROMPT = "payloads/prompts/assess.md"


@pytest.fixture
def existing(blueprint):
    """A blueprint in ordinary use: binary data, Git data, a local environment and a script."""
    (blueprint / "examples/scan.png").write_bytes(PNG)
    script = blueprint / "examples/run.sh"
    script.write_text("#!/bin/sh\necho example\n")
    script.chmod(0o755)
    for private in (".git/HEAD", ".venv/pyvenv.cfg", "node_modules/x/index.js"):
        (blueprint / private).parent.mkdir(parents=True)
        (blueprint / private).write_text("private")
    return blueprint


def everything(root):
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mode)
        for path in root.rglob("*")
        if path.is_file()
    }


def draft_of(root, files, **changes):
    value = {
        "request": "ignored",
        "summary": "Ask for risks as well",
        "topology": current_topology(package_plan(root)).model_dump(),
        "files": [
            {"path": path, "action": action, "reason": "Needed"} for path, action in files.items()
        ],
    }
    return {**value, **changes}


def run(*args, code=0):
    result = runner.invoke(cli.app, [*map(str, args)])
    assert result.exit_code == code, result.output
    return result


@pytest.fixture
def workspace(tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    return folder


# A host agent edits a working copy.


@pytest.fixture
def session(existing, workspace):
    def start(*options, request="Ask for risks as well"):
        result = run("agent", "update", existing, request, "--workspace", workspace, *options)
        return json.loads(result.stdout)

    return start


def submit(value, draft=None, code=0):
    if draft is not None:
        Path(value["write"]).write_text(json.dumps(draft))
    return json.loads(run("agent", "submit", value["session"], code=code).stdout)


def test_an_agent_updates_a_blueprint_in_place(existing, session):
    before = everything(existing)
    value = session("--strict", "--name", "Risk Review")
    assert value["status"] == "write_draft"
    assert all(Path(name).is_file() for name in value["read"])
    shown = json.loads((Path(value["session"]) / "draft-context/blueprint.json").read_text())
    assert [step["id"] for step in shown["topology"]["steps"]] == ["assess", "publish"]
    assert {"path": "examples/scan.png", "bytes": len(PNG), "text": False} in shown["files"]
    assert not any(".git/" in item["path"] for item in shown["files"])

    files = {PROMPT: "change", "examples/run.sh": "delete"}
    value = submit(value, draft_of(existing, files))
    assert (value["status"], value["accepted"]) == ("edit_blueprint", "draft")
    assert everything(existing) == before, "nothing is written before the update passes"

    copy = Path(value["write"])
    with (copy / PROMPT).open("a") as stream:
        stream.write("\nAlso list the main risks.\n")
    (copy / "examples/run.sh").unlink()
    (copy / "knowledge").mkdir()
    (copy / "knowledge/risks.md").write_text("Risk notes\n")
    value = submit(value)
    assert value["status"] == "updated"
    assert value["files"] == {
        "added": ["knowledge/risks.md"],
        "changed": ["manifest.json", PROMPT],
        "removed": ["examples/run.sh"],
    }
    assert value["not_in_draft"] == ["knowledge/risks.md", "manifest.json"]

    after = {name: item for name, item in everything(existing).items() if ".synapsy" not in name}
    assert after.pop("knowledge/risks.md")[0] == b"Risk notes\n"
    assert after[PROMPT][0].endswith(b"main risks.\n")
    # The user's own choice is applied without the agent's help, and nothing else moves.
    assert json.loads(after["manifest.json"][0])["name"] == "Risk Review"
    untouched = set(before) - {PROMPT, "manifest.json", "examples/run.sh"}
    assert {name: after[name] for name in untouched} == {name: before[name] for name in untouched}
    assert "examples/run.sh" not in after

    metadata = existing / ".synapsy"
    kept = Path(value["previous_files"])
    assert (kept / PROMPT).read_bytes() == before[PROMPT][0]
    assert os.access(kept / "examples/run.sh", os.X_OK)
    assert (metadata / "previous/.gitignore").read_text() == "*\n"
    record = json.loads((metadata / "provenance.json").read_text())["updates"][-1]
    assert (record["request"], record["files"]) == ("Ask for risks as well", value["files"])
    assert json.loads((metadata / "verification.json").read_text())["valid"] is True
    for name in ("provenance.json", "verification.json", "update.json"):
        assert str(existing.parent) not in (metadata / name).read_text()
    assert "already updated" in run("agent", "submit", copy.parent, code=2).output


def test_an_agent_can_write_the_result_elsewhere(tmp_path, existing, session):
    before = everything(existing)
    output = tmp_path / "copy"
    value = session("-o", output, "--id", "risk_review")
    value = submit(value, draft_of(existing, {PROMPT: "change"}))
    (Path(value["write"]) / PROMPT).write_text("List the risks.\n")
    value = submit(value)
    assert everything(existing) == before
    assert json.loads((output / "manifest.json").read_text())["id"] == "risk_review"
    assert (output / "examples/scan.png").read_bytes() == PNG
    assert os.access(output / "examples/run.sh", os.X_OK)
    assert not (output / ".git").exists() and "previous_files" not in value


def test_steps_can_be_added_and_later_removed(existing, session, workspace):
    original = json.loads((existing / "workflow.json").read_text())
    code = "payloads/steps/note.py"
    draft = draft_of(existing, {"workflow.json": "change", code: "add"})
    step = {"id": "note", "needs": ["assess"], "purpose": "Count findings"}
    draft["topology"]["steps"].append({**step, "implementation": "handler"})
    value = submit(session(), draft)
    copy = Path(value["write"])
    (copy / "payloads/steps").mkdir()
    (copy / code).write_text(
        "from mn_sdk.blueprint.steps import receive_input, send_output\n\n\n"
        "def run(context):\n"
        "    received = receive_input(context, required_keys=()).payload\n"
        "    return send_output({'count': len(received)})\n"
    )
    added = {"id": "note", "needs": ["assess"], "run": {"handler": "steps.note"}}
    edit_json(copy, "workflow.json", lambda w: w["steps"].append(added))
    value = submit(value)
    assert value["files"]["added"] == [code]
    assert json.loads((existing / "workflow.json").read_text())["steps"][-1] == added

    draft = draft_of(existing, {"workflow.json": "change", code: "delete"}, removed_steps=["note"])
    draft["topology"]["steps"].pop()
    value = submit(session(request="Drop the count"), draft)
    assert value["session"].endswith("blueprint.synapsy-session-2")
    copy = Path(value["write"])
    edit_json(copy, "workflow.json", lambda w: w["steps"].pop())
    (copy / code).unlink()
    assert submit(value)["files"]["removed"] == [code]
    assert json.loads((existing / "workflow.json").read_text()) == original
    assert not (existing / "payloads/steps").exists()
    history = json.loads((existing / ".synapsy/provenance.json").read_text())["updates"]
    assert [item["request"] for item in history] == ["Ask for risks as well", "Drop the count"]


def test_an_update_keeps_what_the_draft_did_not_say(existing, session):
    before = everything(existing)
    value = session()
    draft = draft_of(existing, {PROMPT: "change"})
    lost = {**draft, "topology": {**draft["topology"], "steps": draft["topology"]["steps"][:1]}}
    value = submit(value, lost, code=1)
    assert value["status"] == "correct_draft"
    assert "publish is missing; keep it, or name it in removed_steps" in str(value["problems"])
    value = submit(value, draft)

    assert "Nothing changed" in str(submit(value, code=1)["problems"])
    copy = Path(value["write"])
    (copy / "examples/scan.png").unlink()
    edit_json(copy, "workflow.json", lambda w: w["steps"][1].update(needs=[]))
    value = submit(value, code=1)
    assert value["status"] == "correct_blueprint"
    mismatches = value["problems"]["draft_mismatches"]
    assert any("examples/scan.png: restore it" in item for item in mismatches)
    assert any("/workflow/steps/publish/needs" in item for item in mismatches)
    assert everything(existing) == before


def test_a_broken_copy_is_located_and_never_applied(existing, session):
    before = everything(existing)
    value = submit(session(), draft_of(existing, {"manifest.json": "change"}))
    copy = Path(value["write"])
    (copy / "manifest.json").write_text("{")
    assert "Malformed JSON" in str(submit(value, code=1)["problems"])
    (copy / "manifest.json").write_text("{}")
    findings = submit(value, code=1)["problems"]["findings"]
    assert any(item["path"] == "manifest.json" for item in findings)
    assert everything(existing) == before


def test_a_blueprint_that_changed_meanwhile_is_not_overwritten(existing, session):
    value = submit(session(), draft_of(existing, {PROMPT: "change"}))
    (Path(value["write"]) / PROMPT).write_text("List the risks.\n")
    (existing / "README.md").write_text("Edited by the user\n")
    before = everything(existing)
    assert "changed after this session started" in " ".join(
        run("agent", "submit", value["session"], code=2).output.split()
    )
    assert everything(existing) == before


def test_sessions_stay_outside_the_blueprint(existing, workspace):
    args = ("agent", "update", existing, "x", "--workspace", workspace)
    assert "outside the blueprint" in run(*args, "--session", existing / "s", code=2).output
    assert "outside the blueprint" in run(*args, "-o", existing / "s", code=2).output
    missing = run("agent", "update", workspace / "no", "x", "--workspace", workspace, code=2)
    assert "Not a blueprint folder" in missing.output


# A provider model answers with edits.


class Replies:
    def __init__(self, *replies):
        self.replies, self.names = [json.dumps(item) for item in replies], []

    def complete(self, messages, *, schema=None, name="document"):
        self.names.append(name)
        self.last = messages
        return self.replies.pop(0)


@pytest.fixture
def model(monkeypatch, tmp_path):
    config = tmp_path / "models.json"
    config.write_text("{}")
    monkeypatch.setattr(cli, "load_model_config", lambda *_: None)

    def use(*replies):
        client = Replies(*replies)
        monkeypatch.setattr(cli, "model_client", lambda _: client)
        return client

    use.options = ("--model-config", config)
    return use


CHANGE = {
    "summary": "Ask for risks",
    "documents": {
        "manifest.json": [{"op": "replace", "path": "/version", "value": "1.1.0"}],
        "contracts.json": [
            {
                "op": "add",
                "path": "/outputs/primary/schema/properties/risks",
                "value": {"type": "array", "items": {"type": "string"}},
            }
        ],
    },
    "edits": {PROMPT: [{"old": "Do not invent", "new": "List the main risks. Do not invent"}]},
    "files": {"knowledge/risks.md": "Risk notes\n"},
}
FILES = {
    PROMPT: "change",
    "manifest.json": "change",
    "contracts.json": "change",
    "knowledge/risks.md": "add",
}


def test_a_configured_model_updates_in_place(existing, workspace, model):
    order = list(json.loads((existing / "contracts.json").read_text()))
    wrong = {**CHANGE, "edits": {PROMPT: [{"old": "not there", "new": ""}]}}
    client = model(draft_of(existing, FILES), wrong, CHANGE)
    result = run(
        "update", existing, "Ask for risks", *model.options, "--workspace", workspace, "-f", "json"
    )
    assert client.names == ["synapsy_update_draft", "synapsy_change", "synapsy_change"]
    assert "old occurs 0 times" in client.last[-1]["content"]
    report = json.loads(result.stdout)
    assert report["valid"] is True
    assert report["changes"]["added"] == ["knowledge/risks.md"]
    assert "List the main risks. Do not invent" in (existing / PROMPT).read_text()
    contracts = json.loads((existing / "contracts.json").read_text())
    assert "risks" in contracts["outputs"]["primary"]["schema"]["properties"]
    assert list(contracts) == order


def test_each_stage_can_be_reviewed_before_the_next(tmp_path, existing, workspace, model, fake_mn):
    before = everything(existing)
    common = ("--workspace", workspace)
    draft, change = tmp_path / "draft.json", tmp_path / "change.json"
    model(draft_of(existing, FILES))
    shown = run("update", existing, "Ask", *model.options, *common, "--plan-only", "-o", draft)
    assert "knowledge/risks.md" in shown.output
    model(CHANGE)
    run("update", existing, "--plan", draft, *model.options, *common, "--plan-only", "-o", change)
    assert everything(existing) == before
    # Only a blueprint that was written reaches the runtime.
    assert fake_mn.calls() == []

    applied = run("update", existing, "--plan", change, *common)
    assert "Added to the runtime's custom blueprints" in " ".join(applied.output.split())
    assert len(fake_mn.calls()) == 1
    assert json.loads((existing / "manifest.json").read_text())["version"] == "1.1.0"
    # The saved change belongs to the version it was made for.
    again = run("update", existing, "--plan", change, *common, code=2)
    assert "not the version this change was made for" in " ".join(again.output.split())


def test_a_failed_update_writes_nothing(tmp_path, existing, workspace):
    before = everything(existing)
    change = tmp_path / "change.json"
    broken = {"summary": "x", "documents": {"workflow.json": [{"op": "remove", "path": "/steps"}]}}
    change.write_text(json.dumps(broken))
    result = run("update", existing, "--plan", change, "--workspace", workspace, code=1)
    assert "nothing was written" in " ".join(result.output.split())
    assert everything(existing) == before


@pytest.mark.parametrize(
    "args, message",
    [
        ((), "Say what to change"),
        (("x",), "synapsy agent update"),
        (("x", "--plan-only", "--model-config", "m.json"), "--plan-only needs --output"),
    ],
)
def test_unclear_commands_are_explained(existing, args, message):
    assert message in " ".join(run("update", existing, *args, code=2).output.split())


# Edits.


def change(**values):
    return BlueprintChange.model_validate({"summary": "x", **values})


@pytest.mark.parametrize(
    "operations, expected",
    [
        ([{"op": "add", "path": "/a/-", "value": 3}], {"a": [1, 2, 3], "b/c": {"~": 0}}),
        ([{"op": "add", "path": "/a/0", "value": 0}], {"a": [0, 1, 2], "b/c": {"~": 0}}),
        ([{"op": "remove", "path": "/a/0"}], {"a": [2], "b/c": {"~": 0}}),
        ([{"op": "replace", "path": "/b~1c/~0", "value": None}], {"a": [1, 2], "b/c": {"~": None}}),
        ([{"op": "replace", "path": "", "value": {"z": 1}}], {"z": 1}),
    ],
)
def test_json_edits(tmp_path, operations, expected):
    (tmp_path / "x.json").write_text('{\n    "a": [1, 2],\n    "b/c": {"~": 0}\n}')
    apply_change(change(documents={"x.json": operations}), tmp_path)
    text = (tmp_path / "x.json").read_text()
    assert json.loads(text) == expected
    assert text.startswith('{\n    "') and not text.endswith("\n"), "the file's own style is kept"


@pytest.mark.parametrize(
    "value, message",
    [
        ({"documents": {"x.json": [{"op": "replace", "path": "/no", "value": 1}]}}, "no no"),
        ({"documents": {"x.json": [{"op": "remove", "path": "/a/2"}]}}, "array position 2"),
        ({"documents": {"x.json": [{"op": "add", "path": "/a/-"}]}}, "needs a value"),
        ({"documents": {"no.json": []}}, "Cannot read"),
        ({"edits": {"x.json": [{"old": "1", "new": "2"}]}}, "old occurs 2 times"),
        ({"files": {"../out.py": ""}}, "without traversal"),
        ({"files": {".git/hooks/pre-commit": ""}}, "cannot write this path"),
        ({"files": {".synapsy/plan.json": ""}}, "cannot write this path"),
        ({"files": {"x.json/y": ""}}, "folder"),
        ({"files": {"x.json": ""}, "delete": ["x.json"]}, "also in files"),
        ({"delete": ["no.txt"]}, "not in the blueprint"),
    ],
)
def test_edits_that_do_not_fit_are_explained(tmp_path, value, message):
    root = tmp_path / "root"
    root.mkdir()
    (root / "x.json").write_text('{"a": [1, 1]}')
    with pytest.raises(SynapsyError, match=message):
        apply_change(change(**value), root)
    assert [path.name for path in tmp_path.rglob("*")] == ["root", "x.json"]


# Drafts, checks and the write itself.


@pytest.mark.parametrize("make", [dynamic_plan, motif_plan])
def test_an_unchanged_topology_is_a_valid_draft(tmp_path, catalog, schemas, make):
    """Motifs, dynamic regions and auto-fix in an existing blueprint survive an update."""
    root, edited = tmp_path / "root", tmp_path / "edited"
    root.mkdir()
    assemble(make(catalog), root)
    asked = update_draft_request(root, "Reword it", catalog, schemas)
    topology = asked.context["BLUEPRINT"]["topology"]
    draft = draft_of(root, {"README.md": "change"}, topology=topology)
    draft, feedback = review_update_draft(json_text(draft), root, "Reword it", catalog)
    assert draft, feedback
    base = copy_package(root, edited)
    (edited / "README.md").write_text("# Reworded\n")
    changes, feedback, _ = review_edits(edited, root, base, draft, catalog, schemas)
    assert changes and changes.changed == ["README.md"], feedback


def test_the_user_can_require_that_run_time_changes_go(tmp_path, catalog):
    root = tmp_path / "root"
    root.mkdir()
    assemble(dynamic_plan(catalog), root)
    options = UpdateDraft.model_fields["options"].default_factory()
    options.dynamic = False
    draft = json_text(draft_of(root, {"workflow.json": "change"}))
    _, feedback = review_update_draft(draft, root, "Fix the graph", catalog, options=options)
    assert "the user disabled it" in feedback


def test_declared_public_skills_stay_and_new_ones_need_permission(existing, catalog, schemas):
    entry = catalog.of_kind("public_skill")[0]
    records = [entry.metadata["dependency"], *entry.metadata["requires"]]
    edit_json(existing, "dependencies.json", lambda d: d.update(skills=records))
    draft = UpdateDraft.model_validate(draft_of(existing, {PROMPT: "change"}))
    edited = existing.with_name("edited")
    base = copy_package(existing, edited)
    (edited / PROMPT).write_text("List the risks.\n")
    changes, feedback, _ = review_edits(edited, existing, base, draft, catalog, schemas)
    assert changes, feedback

    other = catalog.of_kind("public_skill")[1].metadata["dependency"]
    edit_json(edited, "dependencies.json", lambda d: d["skills"].append(other))
    changes, feedback, _ = review_edits(edited, existing, base, draft, catalog, schemas)
    assert changes is None and "is not part of the draft" in feedback


def test_a_write_that_fails_halfway_is_undone(existing, catalog, schemas, monkeypatch):
    before = everything(existing)
    edited = existing.with_name("edited")
    base = copy_package(existing, edited)
    (edited / PROMPT).write_text("List the risks.\n")
    (edited / "README.md").write_text("# New\n")
    (edited / "new").mkdir()
    (edited / "new/file.md").write_text("New\n")
    (edited / "examples/run.sh").unlink()
    changes, _, report = review_edits(edited, existing, base, None, catalog, schemas)
    replace, calls = publication._replace, []

    def failing(origin, target):
        calls.append(target)
        if len(calls) == 3:
            raise OSError("disk full")
        replace(origin, target)

    monkeypatch.setattr(publication, "_replace", failing)
    with pytest.raises(OSError, match="disk full"):
        publish_update(
            edited, existing, base, changes, report, request="x", catalog=catalog, schemas=schemas
        )
    assert len(calls) > 3
    after = {name: item for name, item in everything(existing).items() if ".synapsy" not in name}
    assert after == before
    assert not (existing / "new").exists()


def test_links_and_finder_files_are_not_part_of_an_update(existing):
    before = snapshot(existing)
    (existing / ".DS_Store").write_bytes(b"\x00")
    assert not compare(before, snapshot(existing))
    (existing / "link.md").symlink_to("README.md")
    with pytest.raises(SynapsyError, match="symlinks"):
        snapshot(existing)
