import json

from typer.testing import CliRunner

from synapsy.cli import app

runner = CliRunner()


def test_help_and_version():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "create" in result.stdout and "verify" in result.stdout
    assert runner.invoke(app, ["--version"]).stdout.strip() == "0.1.0"


def test_full_cli_create_verify_plan_round_trip(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    plan = tmp_path / "plan.json"
    output = tmp_path / "blueprint"
    args = ["--workspace", str(workspace), "--format", "json"]
    result = runner.invoke(
        app,
        ["create", "Assess supplied evidence", "--offline", "--plan-only", "-o", str(plan), *args],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["valid"]
    assert not output.exists()
    result = runner.invoke(app, ["create", "--plan", str(plan), "-o", str(output), *args])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["verify", str(output), "--strict", *args])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["summary"]["error"] == 0


def test_verify_exit_codes_and_markdown_report(tmp_path, blueprint):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    (blueprint / "SPEC.md").unlink()
    args = ["verify", str(blueprint), "--workspace", str(workspace), "--format", "json"]
    assert runner.invoke(app, args).exit_code == 0
    report = tmp_path / "verification.md"
    result = runner.invoke(app, [*args, "--strict", "--report", str(report)])
    assert result.exit_code == 1
    assert "docs.missing" in report.read_text()
    (blueprint / "manifest.json").write_text("invalid")
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert not json.loads(result.stdout)["valid"]


def test_create_requires_an_explicit_source(tmp_path):
    result = runner.invoke(
        app, ["create", "Solve a problem", "-o", str(tmp_path / "out"), "--format", "json"]
    )
    assert result.exit_code == 2
    assert "creation source" in json.loads(result.stdout)["error"]


def test_json_error_has_no_ansi_or_traceback(tmp_path):
    result = runner.invoke(
        app, ["catalog", "--workspace", str(tmp_path / "missing"), "--format", "json"]
    )
    assert result.exit_code == 2
    assert json.loads(result.stdout)["exit_code"] == 2
    assert "\x1b" not in result.stdout
