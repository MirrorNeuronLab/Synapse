import json

import pytest

from synapsy.verify import verify_blueprint

from .conftest import edit_json


def verify(root, catalog, schemas):
    return verify_blueprint(root, catalog=catalog, schemas=schemas)


def codes(report):
    return {item.code for item in report.findings}


def test_valid_recipe_and_coverage(blueprint, catalog, schemas):
    report = verify(blueprint, catalog, schemas)
    assert report.passes(strict=True)
    assert report.metrics["block_instances"] == 2
    assert report.metrics["name_characters"] == len("Incident Review")
    assert report.checks["sdk_compile"] == "not requested"
    assert report.checks["live_runtime"].startswith("not run")


def test_skill_owned_wit_validates_offline_and_legacy_payloads_are_checked(
    blueprint, catalog, schemas
):
    record = {
        "type": "wit",
        "source": "skill",
        "name": "code_search_skill",
        "version": "1.0.0",
        "sha256": "a" * 64,
    }
    edit_json(
        blueprint, "dependencies.json", lambda doc: doc.setdefault("skills", []).append(record)
    )
    assert verify(blueprint, catalog, schemas).passes(strict=True)
    edit_json(
        blueprint,
        "dependencies.json",
        lambda doc: doc["skills"][-1].update(source="payload", path="wasm/missing.wasm"),
    )
    assert "dependency.wit" in codes(verify(blueprint, catalog, schemas))


@pytest.mark.parametrize(
    "tagline",
    ["x" * 81, "", " leading", "trailing ", "two\nlines", "line\u2028separator", "bad\x7fcontrol"],
)
def test_tagline_standard(blueprint, catalog, schemas, tagline):
    edit_json(blueprint, "manifest.json", lambda data: data.update(tagline=tagline))
    report = verify(blueprint, catalog, schemas)
    assert "schema.manifest" in codes(report)
    assert any(item.pointer == "/tagline" for item in report.findings)
    assert report.metrics["tagline_characters"] == len(tagline)


def test_unicode_tagline_is_character_count_not_bytes(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "manifest.json",
        lambda data: data.update(tagline="界" * 80, description="界" * 100),
    )
    assert verify(blueprint, catalog, schemas).valid


def test_collects_independent_document_failures(blueprint, catalog, schemas):
    (blueprint / "workflow.json").write_text('{"steps": [], "steps": []}')
    (blueprint / "contracts.json").unlink()
    edit_json(blueprint, "execution.json", lambda data: data.update(mode="invented"))
    report = verify(blueprint, catalog, schemas)
    assert sum(item.severity == "error" for item in report.findings) >= 3
    assert {"layout.document", "schema.execution"} <= codes(report)


@pytest.mark.parametrize(
    "reference",
    [
        "../outside.json",
        "/etc/passwd",
        "config/../default.json",
        "C:\\secrets.json",
        "config//default.json",
        "./workflow.json",
    ],
)
def test_package_path_rejection(blueprint, catalog, schemas, reference):
    edit_json(blueprint, "manifest.json", lambda data: data.update(workflow=reference))
    assert "layout.document" in codes(verify(blueprint, catalog, schemas))


def test_symlink_file_and_directory_are_rejected(blueprint, catalog, schemas, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text('{"apiKey": "not-printed"}')
    (blueprint / "escape").symlink_to(outside, target_is_directory=True)
    (blueprint / "escape.json").symlink_to(outside / "secret.json")
    report = verify(blueprint, catalog, schemas)
    assert sum(item.code == "layout.symlink" for item in report.findings) == 2
    assert "not-printed" not in json.dumps(report.to_dict())


def test_graph_cycle_unknown_duplicate_and_mixed_topology(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "workflow.json",
        lambda data: data.update(
            steps=[
                {"id": "assess", "needs": ["publish", "missing"]},
                {"id": "publish", "needs": ["assess"]},
                {"id": "publish"},
            ],
            edges=[],
        ),
    )
    report = verify(blueprint, catalog, schemas)
    assert {
        "graph.cycle",
        "graph.unknown_step",
        "graph.duplicate_step",
        "graph.mixed_edges",
    } <= codes(report)


def test_block_unknown_required_hook_and_mapping(blueprint, catalog, schemas):
    def mutate(data):
        data["steps"]["assess"].update(uses="mn.blocks.domain_operation@1", config={}, hooks={})
        data["steps"]["publish"]["inputs"]["report"]["step_id"] = "missing"
        data["steps"]["extra"] = {"uses": "mn.blocks.future@99", "config": {}}

    edit_json(blueprint, "extensions/mn.blocks.json", mutate)
    assert {
        "block.required_hook",
        "block.upstream",
        "block.unknown",
        "block.unknown_step",
    } <= codes(verify(blueprint, catalog, schemas))


def test_publication_uses_output_contract(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "extensions/mn.blocks.json",
        lambda data: data["steps"]["publish"]["config"].update(artifact_ids=["missing"]),
    )
    assert "block.publication" in codes(verify(blueprint, catalog, schemas))


def test_invalid_versions_and_unknown_components(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "dependencies.json",
        lambda data: data.update(
            skills=[
                {"name": "invented-skill", "version": "1.0.0"},
                {"name": "other-invented-skill", "version": "*"},
            ],
            agents=[{"name": "invented-agent", "version": "1"}],
        ),
    )
    assert {"dependency.unknown", "dependency.version", "agent.declared"} <= codes(
        verify(blueprint, catalog, schemas)
    )


def test_no_payload_execution_and_hook_resolution(blueprint, catalog, schemas, tmp_path):
    marker = tmp_path / "must-not-exist"
    domain = blueprint / "payloads/domain"
    domain.mkdir()
    (domain / "hooks.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\ndef other(context, value):\n    return value\n"
    )
    edit_json(
        blueprint,
        "extensions/mn.blocks.json",
        lambda data: data["steps"]["assess"].update(
            uses="mn.blocks.domain_operation@1", config={}, hooks={"operation": "domain.hooks:run"}
        ),
    )
    report = verify(blueprint, catalog, schemas)
    assert "source.missing_function" in codes(report)
    assert not marker.exists()


def test_secrets_are_detected_without_being_reported(blueprint, catalog, schemas):
    edit_json(
        blueprint, "config/default.json", lambda data: data.update(api_key="private-value-123")
    )
    report = verify(blueprint, catalog, schemas)
    assert "security.secret" in codes(report)
    assert "private-value-123" not in json.dumps(report.to_dict())


def test_named_environment_reference_is_allowed(blueprint, catalog, schemas):
    edit_json(blueprint, "config/default.json", lambda data: data.update(api_key="${NAMED_KEY}"))
    assert "security.secret" not in codes(verify(blueprint, catalog, schemas))


def test_python_syntax_and_stub(blueprint, catalog, schemas):
    (blueprint / "payloads/broken.py").write_text("def broken(:\n")
    (blueprint / "payloads/stub.py").write_text("def run():\n    raise NotImplementedError()\n")
    assert {"source.syntax", "source.stub"} <= codes(verify(blueprint, catalog, schemas))


def test_unknown_required_extension_and_duplicate_roles(blueprint, catalog, schemas):
    edit_json(
        blueprint,
        "manifest.json",
        lambda data: (
            data.update(config="workflow.json"),
            data["extensions"].update(
                {"custom.feature": {"file": "extensions/custom.json", "required": True}}
            ),
        ),
    )
    (blueprint / "extensions/custom.json").write_text('{"$schema": "urn:custom"}')
    assert {"extension.unsupported", "layout.document"} <= codes(
        verify(blueprint, catalog, schemas)
    )


def test_embedded_remote_schema_never_fetches(blueprint, catalog, schemas, monkeypatch):
    import socket

    monkeypatch.setattr(
        socket, "create_connection", lambda *args, **kwargs: pytest.fail("Network access")
    )
    edit_json(
        blueprint,
        "extensions/mn.blocks.json",
        lambda data: data["steps"]["assess"]["config"].update(
            response_schema={"$ref": "https://untrusted.invalid/schema"}
        ),
    )
    assert "contract.remote_schema" in codes(verify(blueprint, catalog, schemas))


def test_optional_docs_warn_and_strict_fails(blueprint, catalog, schemas):
    (blueprint / "SPEC.md").unlink()
    report = verify(blueprint, catalog, schemas)
    assert report.valid
    assert not report.passes(strict=True)


def test_microservice_verifies_its_job_recipe_and_optional_native_client(
    blueprint, catalog, schemas
):
    decl = {
        "name": "nvidia_ocr_skill",
        "type": "microservice",
        "source": "docker",
        "service": "ocr",
    }
    edit_json(blueprint, "dependencies.json", lambda doc: doc.setdefault("skills", []).append(decl))
    assert "dependency.microservice" in codes(verify(blueprint, catalog, schemas))
    model = {
        "model": "job-ocr",
        "provider": "docker_model_runner",
        "backend": "docker",
        "model_spec": {
            "id": "job-ocr",
            "source": "docker",
            "provider": "docker_model_runner",
            "backend": "docker",
            "protocol": "http_json",
            "docker": {"image": "example/ocr@sha256:" + "a" * 64},
        },
    }
    edit_json(
        blueprint,
        "execution.json",
        lambda doc: doc.setdefault("runtime", {}).setdefault("models", {}).update(ocr=model),
    )
    assert verify(blueprint, catalog, schemas).passes(strict=True)
    edit_json(
        blueprint,
        "dependencies.json",
        lambda doc: doc["skills"][-1].update(client_version=">=9999"),
    )
    assert "dependency.version_mismatch" in codes(verify(blueprint, catalog, schemas))
