"""Typer parsing, Rich presentation, and stable machine-readable exit behavior."""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__
from .catalog import load_catalog
from .create import (
    CreationError,
    compose_with_model,
    create_blueprint,
    load_plan,
    offline_plan,
    reference_plan,
    validate_plan,
)
from .io import SynapsyError, json_text, read_text
from .llm import load_model_config, model_client
from .models import VerificationReport
from .reporting import markdown_report, render_report
from .schemas import SchemaBundle
from .verify import verify_blueprint

app = typer.Typer(
    name="synapsy",
    help="Compose and deeply verify MirrorNeuron blueprints.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    rich_markup_mode="rich",
)


class Format(StrEnum):
    text = "text"
    json = "json"
    markdown = "markdown"


def _console(stderr: bool = False) -> Console:
    return Console(stderr=stderr, no_color="NO_COLOR" in os.environ, highlight=False)


def _version(value: bool):
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_version, is_eager=True, help="Show the installed version."
        ),
    ] = False,
):
    pass


def _emit(
    report: VerificationReport,
    format: Format,
    report_path: Path | None = None,
    show_files: bool = True,
) -> None:
    if format == Format.json:
        output = json_text(report.to_dict())
    elif format == Format.markdown:
        output = markdown_report(report)
    else:
        output = None
    if report_path:
        content = (
            markdown_report(report)
            if report_path.suffix.lower() == ".md"
            else json_text(report.to_dict())
        )
        report_path.write_text(content, encoding="utf-8")
    if output is None:
        render_report(report, _console(), show_files=show_files)
    else:
        typer.echo(output, nl=False)


def _error(exc: Exception, format: Format = Format.text):
    if isinstance(exc, ValidationError):
        details = [
            "/" + "/".join(map(str, item["loc"])) + ": " + item["type"]
            for item in exc.errors(include_input=False)
        ]
        exc = SynapsyError("Invalid authoring parameters: " + "; ".join(details))
    if format == Format.json:
        typer.echo(json_text({"error": str(exc), "exit_code": 2}), nl=False)
    else:
        _console(True).print(Text("Error: " + str(exc), style="red"))
    raise typer.Exit(2)


@app.command()
def verify(
    blueprint_folder: Annotated[
        Path,
        typer.Argument(help="Canonical blueprint directory; inspected without executing its code."),
    ],
    workspace: Annotated[
        Path | None, typer.Option(help="Read catalogs and SDK schemas from this workspace.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="JSON file of explicit SDK/catalog locations.")
    ] = None,
    format: Annotated[
        Format, typer.Option("--format", "-f", help="Human or machine-readable report format.")
    ] = Format.text,
    report: Annotated[
        Path | None,
        typer.Option("--report", help="Also save JSON (.json) or Markdown (.md) report."),
    ] = None,
    strict: Annotated[
        bool, typer.Option(help="Return failure for warnings as well as errors.")
    ] = False,
    compile_sdk: Annotated[
        bool,
        typer.Option(
            "--compile",
            help="Explicitly compile with the SDK. May execute trusted StepSpec code; does not submit a job.",
        ),
    ] = False,
    python: Annotated[
        str | None,
        typer.Option(
            "--python", help="Python executable with the intended runtime SDK/components installed."
        ),
    ] = None,
    timeout: Annotated[
        int, typer.Option(min=1, max=600, help="SDK compilation deadline in seconds.")
    ] = 60,
    layout: Annotated[
        bool, typer.Option("--layout/--no-layout", help="Show the file tree in terminal reports.")
    ] = True,
):
    """Report schema, layout, topology, blocks, source, naming and safety findings."""
    try:
        if report and (
            report.is_symlink() or report.resolve().is_relative_to(blueprint_folder.resolve())
        ):
            raise SynapsyError(
                "Save verification reports outside the inspected blueprint, to keep verification read-only"
            )
        catalog = load_catalog(workspace, catalog_config)
        result = verify_blueprint(
            blueprint_folder,
            catalog=catalog,
            compile_sdk=compile_sdk,
            runtime_python=python,
            timeout=timeout,
        )
        _emit(result, format, report, layout)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, format)
    raise typer.Exit(0 if result.passes(strict) else 1)


@app.command()
def create(
    brief: Annotated[
        str | None, typer.Argument(help="Problem to solve. Quote multiword briefs.")
    ] = None,
    output: Annotated[
        Path,
        typer.Option(
            "--output", "-o", help="New output folder; with --plan-only, a new plan JSON file."
        ),
    ] = ...,
    model_config: Annotated[
        Path | None, typer.Option(help="Model config in mn-system-tests/OpenCode provider format.")
    ] = None,
    model: Annotated[
        str | None, typer.Option(help="Select provider/model-id from a multi-model config.")
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            help="Use the deterministic assessment recipe; authoring makes no model calls."
        ),
    ] = False,
    plan: Annotated[
        Path | None, typer.Option(help="Create from a previously reviewed composition plan.")
    ] = None,
    template: Annotated[
        Path | None, typer.Option(help="Adapt a canonical text-based reference blueprint folder.")
    ] = None,
    brief_file: Annotated[
        Path | None, typer.Option(help="Read a longer UTF-8 problem brief from a file.")
    ] = None,
    identifier: Annotated[
        str | None, typer.Option("--id", help="Blueprint package identity.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Display name.")] = None,
    tagline: Annotated[
        str | None, typer.Option(help="Single-line purpose statement, 1–80 characters.")
    ] = None,
    workspace: Annotated[
        Path | None, typer.Option(help="Read-only MirrorNeuron workspace for fresh discovery.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="Explicit SDK/catalog path configuration.")
    ] = None,
    plan_only: Annotated[
        bool, typer.Option(help="Save a validated review plan to -o; do not scaffold.")
    ] = False,
    attempts: Annotated[
        int, typer.Option(min=1, max=5, help="Maximum model responses including validation repair.")
    ] = 2,
    strict: Annotated[bool, typer.Option(help="Reject plans with verification warnings.")] = False,
    compile_sdk: Annotated[
        bool,
        typer.Option(
            "--compile",
            help="Compile trusted generated StepSpecs with the installed SDK before publication.",
        ),
    ] = False,
    python: Annotated[
        str | None,
        typer.Option("--python", help="Python with matching SDK/components for --compile."),
    ] = None,
    format: Annotated[
        Format, typer.Option("--format", "-f", help="Result report format.")
    ] = Format.text,
):
    """Compose, verify, and atomically write a new blueprint. Existing files are never overwritten."""
    try:
        if sum(bool(mode) for mode in (model_config, offline, plan, template)) != 1:
            raise SynapsyError(
                "Choose one creation source: --model-config, --offline, --plan, or --template"
            )
        if model and not model_config:
            raise SynapsyError("--model requires --model-config")
        if brief and brief_file:
            raise SynapsyError("Use a positional brief or --brief-file, not both")
        if plan and any((brief, brief_file, identifier, name, tagline)):
            raise SynapsyError(
                "A reviewed --plan is used unchanged; edit the plan to change its identity or brief"
            )
        if template and (brief or brief_file):
            raise SynapsyError(
                "--template preserves reference behavior; use --model-config to compose a new problem"
            )
        if plan_only and compile_sdk:
            raise SynapsyError("--compile applies to blueprint creation, not --plan-only")
        if output.exists() or output.is_symlink():
            raise SynapsyError("Output already exists; choose a new path")
        if not output.parent.is_dir():
            raise SynapsyError("Output parent directory must exist")
        brief = read_text(brief_file) if brief_file else brief
        if not (plan or template) and (not brief or not brief.strip()):
            raise SynapsyError("Provide a nonempty problem brief")
        catalog = load_catalog(workspace, catalog_config)
        schemas = SchemaBundle(catalog.sdk_root)
        progress = _console(True)
        with (
            progress.status("Discovering and composing blueprint", spinner="dots", speed=1)
            if format == Format.text
            else _quiet_context()
        ):
            if plan:
                proposal = load_plan(plan)
            elif template:
                source_report = verify_blueprint(template, catalog=catalog, schemas=schemas)
                if not source_report.valid:
                    raise CreationError(
                        "Reference blueprint is invalid; repair it before adapting", source_report
                    )
                proposal = reference_plan(
                    template, identifier=identifier, name=name, tagline=tagline
                )
            elif offline:
                proposal = offline_plan(
                    brief, catalog, identifier=identifier, name=name, tagline=tagline
                )
            else:
                connection = load_model_config(model_config, model)
                proposal = compose_with_model(
                    brief,
                    model_client(connection),
                    catalog,
                    schemas=schemas,
                    attempts=attempts,
                    constraints={
                        key: value
                        for key, value in {
                            "id": identifier,
                            "name": name,
                            "tagline": tagline,
                        }.items()
                        if value is not None
                    },
                    scratch=output.parent,
                )
            if plan_only:
                result = validate_plan(proposal, catalog, schemas, scratch=output.parent)
                if not result.passes(strict):
                    raise CreationError("Plan failed verification; output was not created", result)
                with output.open("x", encoding="utf-8") as stream:
                    stream.write(json_text(proposal.model_dump()))
            else:
                result = create_blueprint(
                    proposal,
                    output,
                    catalog=catalog,
                    schemas=schemas,
                    strict=strict,
                    compile_sdk=compile_sdk,
                    runtime_python=python,
                )
        _emit(result, format)
        if format == Format.text:
            progress.print(
                Text(
                    f"Saved {'composition plan' if plan_only else 'blueprint'}: {output.absolute()}",
                    style="green",
                )
            )
    except CreationError as exc:
        if exc.report:
            _emit(exc.report, format)
            if format != Format.json:
                _console(True).print(Text(str(exc), style="red"))
            raise typer.Exit(1) from exc
        _error(exc, format)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, format)


def _quiet_context():
    from contextlib import nullcontext

    return nullcontext()


@app.command("catalog")
def catalog_command(
    workspace: Annotated[
        Path | None, typer.Option(help="MirrorNeuron workspace to inspect.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="JSON catalog locations, resolved relative to this file.")
    ] = None,
    kind: Annotated[
        str | None, typer.Option(help="Filter agent, motif, skill, block, package or blueprint.")
    ] = None,
    search: Annotated[
        str | None, typer.Option(help="Rank entries against a problem brief.")
    ] = None,
    format: Annotated[Format, typer.Option("--format", "-f")] = Format.text,
):
    """Discover current building blocks and their versions without modifying the runtime."""
    try:
        if kind and kind not in {"agent", "motif", "skill", "block", "package", "blueprint"}:
            raise SynapsyError("Unknown catalog kind")
        catalog = load_catalog(workspace, catalog_config)
        entries = catalog.of_kind(kind) if kind else catalog.entries
        if search:
            entries = [
                entry
                for category in ([kind] if kind else sorted({entry.kind for entry in entries}))
                for entry in catalog.rank(search, category, limit=10)
            ]
        if format == Format.json:
            typer.echo(
                json_text({**catalog.to_dict(), "entries": [entry.to_dict() for entry in entries]}),
                nl=False,
            )
        elif format == Format.markdown:
            typer.echo(
                "\n".join(
                    f"- {entry.kind}: `{entry.id}` ({entry.version or 'API-versioned'}) — {entry.description}"
                    for entry in entries
                )
            )
        else:
            table = Table(title=f"MirrorNeuron catalog · {len(entries)} entries", expand=True)
            for title in ("Kind", "Identity", "Version", "Purpose"):
                table.add_column(title)
            for entry in entries:
                table.add_row(
                    entry.kind, Text(entry.id), entry.version or "—", Text(entry.description)
                )
            console = _console()
            console.print(table)
            for note in catalog.notes:
                console.print(Text(note, style="dim"))
    except (SynapsyError, OSError) as exc:
        _error(exc, format)


def main():
    app()
