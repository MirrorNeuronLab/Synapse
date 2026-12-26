"""The runtime extension: one JSON request in, one JSON reply out, and files travel inside."""

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

from synapsy.extension import handle
from synapsy.io import SynapsyError

from .test_dynamics import dynamic_draft, dynamic_plan


def call(operation, root=None, **arguments):
    return handle({"operation": operation, "root": root and str(root), "arguments": arguments})


def answer(name, value):
    return {"path": name, "text": value if isinstance(value, str) else json.dumps(value)}


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "private"
    folder.mkdir()
    return folder


def create(root, catalog):
    call("session.start", root, brief="Search my notes", id="note_search")
    draft = dynamic_draft(catalog).model_dump()
    call("session.submit", root, files=[answer("draft.json", draft)])
    plan = dynamic_plan(catalog).model_dump()
    files = [answer("files/" + name, text) for name, text in plan.pop("files").items()]
    return call("session.submit", root, files=[answer("plan.json", plan), *files])


def test_a_session_travels_as_files(root, catalog):
    begun = call("session.start", root, brief="Search my notes", id="note_search")
    assert (begun["status"], begun["write"]) == ("write_draft", "draft.json")
    sent = {file["path"]: file["text"] for file in begun["files"]}
    assert {"TASK.md", "draft-context/catalog.json"} <= set(sent)
    assert "run `mn synapse submit .`" in sent["TASK.md"]

    wrong = call("session.submit", root, files=[answer("draft.json", {})])
    assert (wrong["status"], wrong["attempts_left"]) == ("correct_draft", 4)
    assert wrong["problems"]
    draft = dynamic_draft(catalog).model_dump()
    planned = call("session.submit", root, files=[answer("draft.json", draft)])
    assert (planned["status"], planned["write"]) == ("write_plan", "plan.json")
    again = call("session.read", root)
    assert again["stage"] == "plan"
    assert {f["path"]: f for f in again["files"]} == {f["path"]: f for f in planned["files"]}

    # A file left out of a correction does not survive from the submission before.
    plan = dynamic_plan(catalog).model_dump()
    code = [answer("files/" + name, text) for name, text in plan.pop("files").items()]
    stale = answer("files/payloads/domain/stale.py", "x = (")
    bad = call("session.submit", root, files=[answer("plan.json", "{}"), *code, stale])
    assert bad["status"] == "correct_plan"
    done = call("session.submit", root, files=[answer("plan.json", plan), *code])
    assert (done["status"], done["blueprint_id"]) == ("created", "note_search")
    package = root / done["package"]
    assert (package / "payloads/domain/match.py").is_file()
    assert not (package / "payloads/domain/stale.py").exists()
    for reply in (begun, wrong, planned, again, bad, done):
        assert str(root) not in json.dumps(reply)


def test_an_update_edits_a_copy(root, tmp_path, catalog):
    made = root / create(root, catalog)["package"]
    update = tmp_path / "update"
    update.mkdir()
    made.rename(update / "source")
    begun = call("session.start", update, brief="Say it better")
    copy = {f["path"]: f for f in begun["files"] if f["path"].startswith("blueprint/")}
    assert "blueprint/manifest.json" in copy
    assert begun["write"] == "draft.json"
    assert str(update) not in json.dumps(begun)


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ([answer("draft.json", "{}"), answer("other.json", "{}")], "not other.json"),
        ([answer("draft.json", "{}"), answer("files/a.py", "")], "not files/a.py"),
        ([answer("../draft.json", "{}")], "Submit draft.json"),
        ([], "Submit draft.json"),
        ([{"path": "draft.json"}], "either text or base64"),
        ([{"path": "draft.json", "base64": "?"}], "Invalid base64"),
        ([answer("draft.json", "{}")] * 2, "each file once"),
    ],
)
def test_only_the_expected_answer_is_accepted(root, files, message):
    call("session.start", root, brief="Search my notes", id="note_search")
    with pytest.raises(SynapsyError, match=message):
        call("session.submit", root, files=files)
    assert not (root / "session/draft.json").exists()


@pytest.mark.parametrize("path", ["files/../../escape.py", "files//a.py", "files/a:b"])
def test_paths_stay_in_the_session(root, catalog, path):
    call("session.start", root, brief="Search my notes", id="note_search")
    draft = dynamic_draft(catalog).model_dump()
    call("session.submit", root, files=[answer("draft.json", draft)])
    with pytest.raises(SynapsyError, match="without traversal"):
        call("session.submit", root, files=[answer("plan.json", "{}"), answer(path, "")])


def test_a_package_is_verified_without_being_kept(root, catalog):
    made = root / create(root, catalog)["package"]
    files = [
        {
            "path": path.relative_to(made).as_posix(),
            "base64": base64.b64encode(path.read_bytes()).decode(),
        }
        for path in made.rglob("*")
        if path.is_file() and ".synapsy" not in path.parts
    ]
    report = call("verify", files=files)
    assert report["valid"], report["findings"]
    broken = [file for file in files if file["path"] != "workflow.json"]
    assert not call("verify", files=broken)["valid"]


def test_catalog_and_skill():
    found = call("catalog", kind="skill", search="write a report")["items"]
    assert found and {entry["kind"] for entry in found} == {"skill"}
    with pytest.raises(SynapsyError, match="Unknown catalog kind"):
        call("catalog", kind="planet")
    [skill] = [f for f in call("skill")["files"] if f["path"] == "SKILL.md"]
    assert "mn synapse start" in skill["text"]


def test_the_process_answers_errors_as_json(tmp_path):
    def run(text):
        done = subprocess.run(
            [sys.executable, "-m", "synapsy.extension"],
            input=text,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            check=True,
        )
        return json.loads(done.stdout)

    assert run('{"operation":"skill"}')["ok"]
    for text, message in [
        ("{", "Malformed JSON"),
        ('{"operation":"shell"}', "Unknown Synapsy extension operation"),
        ('{"operation":"catalog","arguments":{"path":"/"}}', "Invalid request: path"),
        (json.dumps({"operation": "session.read", "root": str(tmp_path)}), "Not a Synapsy"),
    ]:
        reply = run(text)
        assert not reply["ok"] and message in reply["error"], reply
        assert str(Path(tmp_path).resolve()) not in reply["error"]
