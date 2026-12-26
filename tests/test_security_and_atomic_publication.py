from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from synapsy.checks.source import check_document_values, is_literal_secret
from synapsy.io import SynapsyError, json_document, package_path, parse_json, relative_path
from synapsy.models import VerificationReport
from synapsy.update.package import compare, snapshot
from synapsy.update.publication import check_output, publish_update


def test_strict_json_and_package_path_traversal_guards(tmp_path: Path):
    with pytest.raises(SynapsyError, match="Duplicate JSON property"):
        parse_json('{"a": 1, "a": 2}')

    with pytest.raises(SynapsyError, match="Non-finite JSON numbers"):
        parse_json('{"score": NaN}')

    with pytest.raises(SynapsyError, match="several fenced blocks"):
        json_document('Intro\n```json\n{"a": 1}\n```\nMiddle\n```json\n{"b": 2}\n```')

    assert parse_json(json_document('Reasoning first:\n{"ok": true}\ntrailing note')) == {
        "ok": True
    }

    for unsafe in [
        "",
        ".",
        "..",
        "/etc/passwd",
        "../outside.json",
        "payloads/../../secret.txt",
        "payloads\\win.py",
        "C:drive.json",
        "payloads//double.py",
        "payloads/bad\x00name.py",
    ]:
        with pytest.raises(SynapsyError):
            relative_path(unsafe)

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "link.txt").symlink_to(outside)
    with pytest.raises(SynapsyError, match="symlinks are not allowed"):
        package_path(pkg, "link.txt")


def test_document_value_checks_reject_literal_credentials_includes_and_bad_assets(tmp_path: Path):
    assert is_literal_secret("api_key", "sk-real-secret-value") is True
    assert is_literal_secret("api_key", "${OPENAI_API_KEY}") is False
    assert is_literal_secret("api_key", "{env:OPENAI_API_KEY}") is False
    assert is_literal_secret("api_key", "env:OPENAI_API_KEY") is False
    assert is_literal_secret("password", "changeme") is False

    pkg = tmp_path / "bp"
    pkg.mkdir()
    huge_prompt = pkg / "huge_prompt.md"
    huge_prompt.write_bytes(b"p" * (262144 + 1))

    documents = {
        "config": {
            "provider": {"api_key": "hardcoded-live-key"},
            "nested": {"$file": "/etc/passwd"},
            "agent": {
                "prompt_file": "@/huge_prompt.md",
                "missing_asset": "@/does_not_exist.json",
                "escape_asset": "@/../escape.json",
            },
        }
    }
    report = VerificationReport(str(pkg), "test-schemas")
    check_document_values(documents, {"config": "config.json"}, pkg, report)
    codes = {finding.code for finding in report.findings}
    assert "security.secret" in codes
    assert "format.include" in codes
    assert "source.asset" in codes
    # Ensure the literal secret value itself was redacted from diagnostic messages.
    assert all("hardcoded-live-key" not in finding.message for finding in report.findings)


def test_update_publication_guards_nested_outputs_drift_and_rolls_back_on_mid_write_failure(
    tmp_path: Path,
):
    source = tmp_path / "source_bp"
    edited = tmp_path / "edited_bp"
    source.mkdir()
    edited.mkdir()

    (source / "manifest.json").write_text('{"name": "v1"}\n', encoding="utf-8")
    (source / "obsolete.txt").write_text("remove-me\n", encoding="utf-8")
    base = snapshot(source)

    (edited / "manifest.json").write_text('{"name": "v2"}\n', encoding="utf-8")
    (edited / "payloads").mkdir()
    (edited / "payloads" / "added.py").write_text("x = 1\n", encoding="utf-8")
    changes = compare(base, snapshot(edited))

    # Output path inside source blueprint must be rejected.
    with pytest.raises(SynapsyError, match="outside the blueprint"):
        check_output(source / "nested_out", source)

    class _StubMeta:
        fingerprint = "fp-123"

    report = VerificationReport(str(source), "test")

    # Simulate failure during _metadata after files were already mutated in place:
    # publish_update must restore changed/removed files and delete newly added files & empty dirs!
    with patch(
        "synapsy.update.publication._metadata",
        side_effect=OSError("simulated disk full during metadata write"),
    ):
        with pytest.raises(OSError, match="simulated disk full"):
            publish_update(
                edited,
                source,
                base,
                changes,
                report,
                request="upgrade manifest",
                catalog=_StubMeta(),
                schemas=_StubMeta(),
            )

    assert (source / "manifest.json").read_text(encoding="utf-8") == '{"name": "v1"}\n'
    assert (source / "obsolete.txt").read_text(encoding="utf-8") == "remove-me\n"
    assert not (source / "payloads" / "added.py").exists()
    assert not (source / "payloads").exists()

    # Concurrent modification of source after base snapshot must refuse in-place overwrite.
    (source / "manifest.json").write_text('{"name": "concurrent-edit"}\n', encoding="utf-8")
    with pytest.raises(SynapsyError, match="blueprint changed after this update started"):
        publish_update(
            edited,
            source,
            base,
            changes,
            report,
            request="upgrade manifest",
            catalog=_StubMeta(),
            schemas=_StubMeta(),
        )
