"""Output contracts, report projection and rendered verification reports."""

from io import StringIO

import pytest
from rich.console import Console

from synapsy.checks.blocks import check_outputs, publication_config
from synapsy.io import SynapsyError
from synapsy.models import VerificationReport
from synapsy.reporting import markdown_report, render_report


def contracts(*artifacts, **outputs):
    return {"outputs": {"artifacts": list(artifacts), **outputs}}


def record(identifier, path, **extra):
    return {"artifact_id": identifier, "path": path, **extra}


def test_publication_projects_formats_schemas_and_the_web_page():
    config = publication_config(
        {"artifact_ids": ["data", "notes", "page", "ui"], "title": "Report"},
        contracts(
            record("data", "data.json", required_fields=["score"]),
            record("notes", "notes", mime_type="text/markdown", optional=True),
            record("page", "page.html"),
            record("other", "other.html"),
            record("ui", "web_ui.json"),
        ),
    )
    assert config == {
        "title": "Report",
        "artifacts": [
            {
                "id": "data",
                "path": "data.json",
                "format": "json",
                "required": True,
                "schema": {"type": "object", "required": ["score"]},
            },
            {"id": "notes", "path": "notes", "format": "markdown", "required": False},
            {"id": "page", "path": "page.html", "format": "html", "required": True},
            {
                "id": "ui",
                "path": "web_ui.json",
                "format": "web_ui",
                "required": True,
                "target": "page",
            },
        ],
    }


@pytest.mark.parametrize(
    "config,message",
    [
        ({}, "distinct artifact_ids"),
        ({"artifact_ids": []}, "distinct artifact_ids"),
        ({"artifact_ids": ["a", "a"]}, "distinct artifact_ids"),
        ({"artifact_ids": ["a"], "artifacts": []}, "choose artifact_ids"),
        ({"artifact_ids": ["missing"]}, "undeclared"),
        ({"artifact_ids": ["a"]}, "supports JSON"),
        ({"artifact_ids": ["ui"]}, "exactly one"),
        ({"artifact_ids": ["ui", "p1", "p2"]}, "exactly one"),
        ({"artifact_ids": ["up"]}, "path"),
    ],
)
def test_unpublishable_reports_are_refused(config, message):
    document = contracts(
        record("a", "a.bin"),
        record("ui", "web_ui.json"),
        record("p1", "1.html"),
        record("p2", "2.html"),
        record("up", "../secret.json"),
    )
    with pytest.raises(SynapsyError, match=message):
        publication_config(config, document)


def findings(document):
    report = VerificationReport("b", "test")
    check_outputs(document, report, "contracts.json")
    return {(item.severity, item.code) for item in report.findings}


@pytest.mark.parametrize(
    "document,expected",
    [
        (contracts(record("a", "a.json")), set()),
        ({}, {("warning", "output.missing")}),
        ({"outputs": []}, {("error", "output.contract")}),
        ({"outputs": {"artifacts": {}}}, {("error", "output.contract")}),
        (contracts({"path": "a.json"}), {("error", "output.contract")}),
        (contracts(record("a", "1"), record("a", "2")), {("error", "output.contract")}),
        (contracts(primary={"path": "a"}), {("error", "output.contract")}),
        (
            contracts(record("a", "1"), primary={"id": "a", "path": "2"}),
            {("error", "output.contract")},
        ),
        (contracts(record("a", "/etc/x")), {("error", "output.path")}),
        (contracts(record("a", "x"), record("b", "x")), {("warning", "output.duplicate_path")}),
        (contracts(record("a", "x", required="yes")), {("error", "output.optionality")}),
        (
            contracts(record("a", "x", required=True, optional=True)),
            {("error", "output.optionality")},
        ),
    ],
)
def test_output_contract_findings(document, expected):
    assert findings(document) == expected


@pytest.fixture
def report():
    result = VerificationReport("review", "packaged", files=["manifest.json", "payloads/a/b.py"])
    result.checks["sdk_compile"] = "a | b\nc"
    result.metrics.update(files=2, tagline_characters=12)
    result.add("error", "x.bad", "c", "Wrong [bold]value[/bold]", "a.json", "/k", "Fix it", 3)
    result.add("warning", "x.warn", "c", "Careful")
    return result


def test_markdown_escapes_table_cells_and_locates_findings(report):
    text = markdown_report(report)
    assert "# Blueprint verification: FAIL" in text
    assert "1 errors · 1 warnings · 0 notes" in text
    assert "| sdk_compile | a \\| b c |" in text
    assert "Location: `a.json/k:3`" in text and "Location: `package`" in text
    assert "Fix: Fix it" in text
    clean = markdown_report(VerificationReport("review", "packaged"))
    assert "verification: PASS" in clean and "No findings" in clean


def test_the_terminal_report_shows_messages_literally(report):
    output = StringIO()
    render_report(report, Console(file=output, width=200, color_system=None))
    text = output.getvalue()
    for expected in (
        "Verification failed",
        "Wrong [bold]value[/bold]",
        "12 / 80 maximum",
        "a.json/k:3",
        "b.py",
    ):
        assert expected in text
    output.truncate(0)
    render_report(report, Console(file=output, width=200, color_system=None), show_files=False)
    assert "Package layout" not in output.getvalue()
