import json
import os
import subprocess

import pytest

from synapsy.create import create_blueprint, reference_plan
from synapsy.verify import verify_blueprint

from .conftest import edit_json


def codes(report):
    return {finding.code for finding in report.findings}


@pytest.mark.parametrize("field", ["configs", "default_config"])
@pytest.mark.parametrize("value", [None, True, 5, "unknown", [], [1], {}])
def test_invalid_llm_shapes_produce_reports(blueprint, catalog, schemas, field, value):
    edit_json(blueprint, "extensions/mn.llm.json", lambda document: document.update({field: value}))
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    assert not report.valid


def test_frozen_worker_defaults_are_checked(blueprint, catalog, schemas):
    edit_json(blueprint, "execution.json", lambda data: data.pop("defaults"))
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    assert "execution.required_input" in codes(report)
    assert any("image" in finding.message for finding in report.findings)


def test_inherited_stereotype_must_match_selected_agent(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "execution.json",
        lambda data: data["defaults"]["worker"].update(
            uses="mn-agents.worker.python_host@1",
            **{"with": {"stereotype": "blueprint_host_worker"}},
        ),
    )
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    assert "execution.stereotype" in codes(report)


def test_public_payload_api_is_derived_from_sdk_contract(blueprint, catalog, schemas):
    (blueprint / "payloads/forbidden.py").write_text(
        "from mn_sdk.blueprints.compiler import compile_blueprint\n"
    )
    (blueprint / "payloads/allowed.py").write_text(
        "from mn_sdk.blueprint.hooks import BlockContext\n"
    )
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    findings = [finding for finding in report.findings if finding.code == "source.payload_api"]
    assert [finding.path for finding in findings] == ["payloads/forbidden.py"]


def test_broken_local_schema_reference_is_reported(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "extensions/mn.blocks.json",
        lambda data: data["steps"]["assess"]["config"].update(
            response_schema={"$ref": "#/$defs/missing"}
        ),
    )
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    assert "contract.schema_reference" in codes(report)


def test_secrets_and_json_in_unreferenced_assets(blueprint, catalog, schemas):
    (blueprint / "payloads/secret.json").write_text('{"password":"keep-private"}')
    (blueprint / "payloads/bad.json").write_text("{broken")
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas)
    assert {"security.secret", "source.json"} <= codes(report)
    assert "keep-private" not in json.dumps(report.to_dict())


def test_reference_preserves_custom_paths_legal_terms_and_documentation(
    tmp_path, blueprint, catalog, schemas
):
    (blueprint / "process.json").write_bytes((blueprint / "workflow.json").read_bytes())
    (blueprint / "workflow.json").unlink()
    (blueprint / "LICENSE.md").write_text("Custom legal terms")
    edit_json(
        blueprint,
        "manifest.json",
        lambda data: data.update(workflow="process.json", license="LICENSE.md", terms="LICENSE.md"),
    )
    plan = reference_plan(blueprint, identifier="new_reference")
    output = tmp_path / "copied"
    create_blueprint(plan, output, catalog=catalog, schemas=schemas)
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["workflow"] == "process.json"
    assert manifest["license"] == manifest["terms"] == "LICENSE.md"
    assert (output / "LICENSE.md").read_text() == "Custom legal terms"
    assert (output / "README.md").read_bytes() == (blueprint / "README.md").read_bytes()
    assert manifest["extensions"]["mn.blocks"]["file"] == "extensions/mn.blocks.json"


def test_compile_is_opt_in_and_errors_are_located(blueprint, catalog, schemas, monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args,
            1,
            json.dumps(
                {
                    "ok": False,
                    "type": "BlueprintError",
                    "issues": [
                        {
                            "code": "blueprint.compilation",
                            "path": "workflow.json",
                            "pointer": "/steps/0",
                            "message": "Missing dependency; api_key=never-display",
                        }
                    ],
                }
            ),
            "",
        )

    monkeypatch.setattr(subprocess, "run", run)
    assert verify_blueprint(blueprint, catalog=catalog, schemas=schemas).valid
    assert calls == []
    report = verify_blueprint(blueprint, catalog=catalog, schemas=schemas, compile_sdk=True)
    assert calls
    assert not report.valid
    assert "never-display" not in json.dumps(report.to_dict())
    assert any(finding.pointer == "/steps/0" for finding in report.findings)


@pytest.mark.parametrize(
    "failure", [OSError("missing interpreter"), subprocess.TimeoutExpired("python", 1)]
)
def test_compile_process_failures_are_reports(blueprint, catalog, schemas, monkeypatch, failure):
    def run(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", run)
    report = verify_blueprint(
        blueprint, catalog=catalog, schemas=schemas, compile_sdk=True, timeout=1
    )
    assert not report.valid


@pytest.mark.integration
def test_real_sdk_compile_and_block_replay(tmp_path, plan, catalog, schemas):
    python = os.environ.get("SYNAPSY_TEST_RUNTIME_PYTHON")
    if not python:
        pytest.skip("Set SYNAPSY_TEST_RUNTIME_PYTHON to opt into local SDK qualification")
    output = tmp_path / "compiled"
    report = create_blueprint(
        plan, output, catalog=catalog, schemas=schemas, compile_sdk=True, runtime_python=python
    )
    assert report.checks["sdk_compile"].startswith("passed")
    script = """
import json,sys
from pathlib import Path
from mn_blueprint_blocks.testing import BlockHarness
from mn_sdk.blueprints.block_outputs import publication_artifacts
root=Path(sys.argv[1])
blocks=json.loads((root/'extensions/mn.blocks.json').read_text())['steps']
assessment=blocks['assess']
prompt_file=assessment['config'].pop('prompt_file')
assessment['config']['prompt']=(root/prompt_file[2:]).read_text()
result=json.loads((root/'examples/expected_result.json').read_text())
model_output={'document':{'title':'Synthetic qualification','sections':[]},'data':{'result':result}}
h=BlockHarness(root/'qualification')
capability=h.capability('assess',lambda request:model_output,idempotent=True)
options={'invocation_id':'assessment','capabilities':{'assess':capability}}
first=h.run(assessment,{'case':{'facts':['synthetic']}},**options)
assert h.value(first)==model_output
assert h.run(assessment,{'case':{'facts':['synthetic']}},**options)==first
assert len(h.calls)==1
publication=blocks['publish']
publication['config']=publication_artifacts(publication['config'],json.loads((root/'contracts.json').read_text()))
publish=h.capability('publish',lambda request:{'received':request.data['report']['data']['result']},idempotent=True)
published=h.run(publication,{'report':h.value(first)},invocation_id='publication',capabilities={'publish':publish})
assert h.value(published)['received']==result
print('SDK block composition and durable replay passed with synthetic I/O')
"""
    result = subprocess.run(
        [python, "-I", "-B", "-c", script, str(output)],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
