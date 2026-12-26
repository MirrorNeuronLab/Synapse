"""Agent mode: the host agent's model writes files; Synapsy asks, checks and assembles."""

import json
import re
from importlib.resources import files

import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from synapsy import skill_setup
from synapsy.cli import app
from synapsy.io import json_text

from .test_dynamics import dynamic_draft, dynamic_plan

runner = CliRunner()


def call(*args, code=0):
    result = runner.invoke(app, ["agent", *map(str, args)])
    assert result.exit_code == code, result.output
    return result


@pytest.fixture
def session(tmp_path, monkeypatch):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    for name in ("SYNAPSY_MODEL", "SYNAPSY_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    def start(*options):
        output = tmp_path / "note_search"
        result = call("start", "Search my notes", "-o", output, "--workspace", workspace, *options)
        value = json.loads(result.stdout)
        assert value["status"] == "write_draft"
        return output, value

    return start


def submit(value, answer, *options, code=0):
    from pathlib import Path

    folder = Path(value["session"])
    Path(value["write"]).write_text(answer)
    return json.loads(call("submit", folder, *options, code=code).stdout)


def test_an_agent_creates_a_dynamic_workflow_without_a_provider(tmp_path, session, catalog):
    from pathlib import Path

    output, value = session("--dynamic", "--auto-fix", "--id", "note_search", "--strict")
    folder = Path(value["session"])
    assert all(Path(name).is_file() for name in value["read"])
    asked = json.loads((folder / "draft-context/input.json").read_text())
    assert asked["options"] == {"dynamic": True, "auto_fix": True, "public_skills": []}

    # A wrong answer is explained and costs an attempt, not the session.
    draft = dynamic_draft(catalog).model_dump()
    broken = {**draft, "topology": {**draft["topology"], "dynamic": None}}
    value = submit(value, json.dumps(broken), code=1)
    assert (value["status"], value["attempts_left"]) == ("correct_draft", 4)
    assert "the user requires it" in json.dumps(value["problems"])

    value = submit(value, "Here it is:\n```json\n" + json.dumps(draft) + "\n```")
    assert (value["status"], value["accepted"]) == ("write_plan", "draft")
    # The user's brief and choices win over what the model wrote.
    kept = json.loads((folder / "accepted-draft.json").read_text())
    assert (kept["brief"], kept["options"]["dynamic"]) == ("Search my notes", True)

    # Code arrives as ordinary files, outside the plan's JSON.
    plan = dynamic_plan(catalog).model_dump()
    for name, text in plan.pop("files").items():
        target = folder / "files" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    value = submit(value, json_text(plan))
    assert value["status"] == "created"
    assert (output / "payloads/domain/match.py").is_file()
    assert "already created" in call("submit", folder, code=2).output


def test_a_file_has_one_home(session, catalog):
    from pathlib import Path

    _, value = session()
    folder = Path(value["session"])
    value = submit(value, dynamic_draft(catalog).model_dump_json())
    (folder / "files/tests").mkdir(parents=True)
    (folder / "files/tests/test_notes.py").write_text("")
    value = submit(value, dynamic_plan(catalog).model_dump_json(), code=1)
    assert "not both: tests/test_notes.py" in value["problems"]["error"]


def test_attempts_are_limited(session):
    _, value = session("--attempts", "2")
    assert submit(value, "{}", code=1)["attempts_left"] == 1
    assert submit(value, "not json", code=1)["attempts_left"] == 0
    assert "No valid draft after 2" in call("submit", value["session"], code=2).output


def test_nothing_is_overwritten(tmp_path, session):
    output, _ = session()
    repeated = call("start", "Again", "-o", output, code=2)
    assert "Session folder already exists" in repeated.output.replace("\n", " ")
    output.mkdir()
    assert "already exists" in call("start", "Again", "-o", output, code=2).output


def test_only_whitelisted_public_skills_can_be_allowed(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    args = ("start", "x", "-o", tmp_path / "x", "--workspace", workspace, "--allow-skill", "evil")
    assert "whitelist" in call(*args, code=2).output
    assert not list(tmp_path.glob("x*"))


# The skill that Claude and Codex read.


def test_skill_is_installed_updated_and_checked(tmp_path):
    names = ["claude", "codex"]
    assert not skill_setup.setup(names, home=tmp_path, check=True)["ready"]
    assert not list(tmp_path.iterdir())
    result = skill_setup.setup(names, home=tmp_path)
    assert result["ready"]
    for folder in (".claude/skills/synapsy", ".agents/skills/synapsy"):
        assert (tmp_path / folder / "SKILL.md").read_text().startswith("---\nname: synapsy\n")
        assert (tmp_path / folder / "agents/openai.yaml").is_file()
    assert {a["status"] for a in skill_setup.setup(names, home=tmp_path)["agents"].values()} == {
        "current"
    }


def test_an_older_untouched_copy_is_updated(tmp_path, monkeypatch):
    current = skill_setup.skill_files()
    monkeypatch.setattr(skill_setup, "skill_files", lambda: {"SKILL.md": b"old", "gone.md": b"x"})
    skill_setup.setup(["claude"], home=tmp_path)
    monkeypatch.setattr(skill_setup, "skill_files", lambda: current)
    result = skill_setup.setup(["claude"], home=tmp_path)
    assert result["agents"]["claude"]["status"] == "updated"
    folder = tmp_path / ".claude/skills/synapsy"
    assert not (folder / "gone.md").exists()
    assert skill_setup.skill_status(folder) == "current"


@pytest.mark.parametrize("state", ["edited", "not from synapsy", "linked"])
def test_the_users_own_skill_folder_is_left_alone(tmp_path, state):
    folder = tmp_path / ".claude/skills/synapsy"
    if state == "edited":
        skill_setup.setup(["claude"], home=tmp_path)
    else:
        folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("mine")
    if state == "linked":
        folder.rename(tmp_path / "elsewhere")
        folder.symlink_to(tmp_path / "elsewhere")
    result = skill_setup.setup(["claude"], home=tmp_path)
    assert (result["ready"], result["agents"]["claude"]["status"]) == (False, state)
    assert (folder / "SKILL.md").read_text() == "mine"


def test_the_skills_setup_guide_fits_the_bundled_schema():
    text = skill_setup.skill_files()["SKILL.md"].decode()
    block = re.search(r"```json\n(.*?)```", text, re.DOTALL)
    document = json.loads(block[1])
    schema = json.loads((files("synapsy") / "data/schemas/extensions/ui.schema.json").read_text())
    Draft202012Validator(schema).validate({"$schema": schema["$id"], **document})
    [field] = document["setup_guide"]["fields"]
    assert f'{{"config_path": "{field["path"]}"}}' in text


def test_the_skill_uses_only_the_runtime_command():
    text = skill_setup.skill_files()["SKILL.md"].decode()
    used = set(re.findall(r"\bmn synapse ([a-z]+)", text)) - {"commands", "command"}
    assert used == {"start", "update", "catalog", "verify"}
    assert "mn extension add synapse" in text
    assert not re.search(r"\bsynapsy (agent|verify|catalog|create|update|setup)\b", text)
