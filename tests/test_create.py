import json

import pytest

from synapsy.create import (
    CreationError,
    compose_with_model,
    create_blueprint,
    parse_plan,
    validate_plan,
)
from synapsy.io import SynapsyError


class Responses:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def complete(self, messages):
        self.calls.append(list(messages))
        return next(self.responses)


def test_create_is_deterministic_and_never_overwrites(tmp_path, plan, catalog, schemas):
    a, b = tmp_path / "a", tmp_path / "b"
    assert create_blueprint(plan, a, catalog=catalog, schemas=schemas).valid
    create_blueprint(plan, b, catalog=catalog, schemas=schemas)
    for path in a.rglob("*"):
        if path.is_file() and ".synapsy" not in path.parts:
            assert path.read_bytes() == (b / path.relative_to(a)).read_bytes()
    with pytest.raises(SynapsyError, match="already exists"):
        create_blueprint(plan, a, catalog=catalog, schemas=schemas)
    assert json.loads((a / "manifest.json").read_text())["id"] == plan.id


def test_invalid_plan_does_not_publish_or_leave_staging(tmp_path, plan, catalog, schemas):
    plan.workflow["steps"][1]["needs"] = ["missing"]
    output = tmp_path / "invalid"
    with pytest.raises(CreationError) as error:
        create_blueprint(plan, output, catalog=catalog, schemas=schemas)
    assert not error.value.report.valid
    assert not output.exists()
    assert not list(tmp_path.glob(".synapsy-create-*"))


@pytest.mark.parametrize(
    "path",
    [
        "../escape.py",
        "/tmp/escape",
        "manifest.json",
        "config/default.json",
        ".git/config",
        "payloads/../../escape",
    ],
)
def test_model_file_paths_cannot_override_owned_documents(tmp_path, plan, catalog, schemas, path):
    plan.files[path] = "not authorized"
    with pytest.raises(SynapsyError):
        create_blueprint(plan, tmp_path / "output", catalog=catalog, schemas=schemas)
    assert not (tmp_path / "output").exists()


def test_model_repair_is_bounded_and_uses_validation_feedback(tmp_path, plan, catalog, schemas):
    invalid = plan.model_dump()
    invalid["workflow"]["steps"][1]["needs"] = ["missing"]
    client = Responses(json.dumps(invalid), plan.model_dump_json())
    actual = compose_with_model(
        "Assess supplied evidence", client, catalog, schemas=schemas, attempts=2, scratch=tmp_path
    )
    assert actual == plan
    assert len(client.calls) == 2
    assert "graph.unknown_step" in client.calls[1][-1]["content"]
    assert not list(tmp_path.glob(".synapsy-check-*"))


def test_no_silent_recipe_fallback_after_bad_model_output(tmp_path, catalog, schemas):
    client = Responses("not JSON", "{broken}")
    with pytest.raises(CreationError, match="No valid composition"):
        compose_with_model("A custom workflow", client, catalog, schemas=schemas, scratch=tmp_path)
    assert len(client.calls) == 2


def test_model_must_preserve_explicit_constraints(tmp_path, plan, catalog, schemas):
    client = Responses(plan.model_dump_json())
    with pytest.raises(CreationError):
        compose_with_model(
            "Assess",
            client,
            catalog,
            schemas=schemas,
            attempts=1,
            constraints={"id": "required_id"},
            scratch=tmp_path,
        )


def test_fenced_json_and_strict_plan_schema(plan):
    assert parse_plan("```json\n" + plan.model_dump_json() + "\n```") == plan
    data = plan.model_dump()
    data["shell_command"] = "echo not-executed"
    with pytest.raises(SynapsyError, match="extra_forbidden"):
        parse_plan(json.dumps(data))


def test_generated_contract_tests_are_runnable(tmp_path, plan, catalog, schemas):
    import subprocess
    import sys

    output = tmp_path / "blueprint"
    create_blueprint(plan, output, catalog=catalog, schemas=schemas)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(output / "tests")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_valid_plan_reports_without_publishing(tmp_path, plan, catalog, schemas):
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert report.valid
    assert report.blueprint == plan.id
    assert list(tmp_path.iterdir()) == [tmp_path / "workspace"]
