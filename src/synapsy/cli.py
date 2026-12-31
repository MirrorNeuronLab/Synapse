"""Typer parsing, Rich presentation, and stable machine-readable exit behavior."""

from __future__ import annotations

import os
import tempfile
from enum import StrEnum
from itertools import chain, count
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import __version__, agent
from .catalog import KINDS, load_catalog
from .create import (
    CreationError,
    compose_draft,
    create_blueprint,
    fill_draft,
    load_composition,
    offline_plan,
    reference_plan,
    validate_plan,
)
from .io import SynapsyError, json_text, read_text
from .llm import load_model_config, model_client
from .models import (
    AuthoringOptions,
    BlueprintChange,
    BlueprintPlan,
    CompositionDraft,
    Proposal,
    UpdateDraft,
    VerificationReport,
)
from .reporting import markdown_report, render_report
from .runtime import add_to_runtime, describe
from .schemas import SchemaBundle
from .skill_setup import AGENTS, setup
from .update import (
    Changes,
    apply_change,
    compose_change,
    compose_update_draft,
    copy_package,
    load_update,
    publish_update,
    review_edits,
    snapshot,
    version_of,
)
from .update.improvement import NEXT_STEP, load_evidence
from .update.publication import check_output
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


DynamicOption = Annotated[
    bool | None,
    typer.Option(
        "--dynamic/--no-dynamic",
        help="Require or forbid run-time graph changes; by default the composer decides.",
    ),
]
AutoFixOption = Annotated[
    bool | None,
    typer.Option(
        "--auto-fix/--no-auto-fix",
        help="Require or forbid advisor-guided repair of failed steps; by default the composer decides.",
    ),
]
NoImportOption = Annotated[
    bool,
    typer.Option(
        "--no-import",
        help="Do not add the finished blueprint to the installed MirrorNeuron runtime.",
    ),
]
EvidenceOption = Annotated[
    Path | None,
    typer.Option(
        help="Improve a policy from an improvement-request of run_experience_skill; "
        "nothing else may change."
    ),
]
AllowSkillOption = Annotated[
    list[str] | None,
    typer.Option(
        "--allow-skill",
        help="Allow a whitelisted public Agent Skill; repeat for more. See: synapsy catalog --kind public_skill.",
    ),
]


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
    changes: Changes | None = None,
    runtime: dict | None = None,
) -> None:
    if format == Format.json:
        extra = {"changes": changes.to_dict()} if changes else {}
        if runtime:
            extra["runtime"] = runtime
        output = json_text({**report.to_dict(), **extra})
    elif format == Format.markdown:
        output = markdown_report(report)
        if changes:
            output += "\n## Files\n\n" + "\n".join(f"- {line}" for line in _changed(changes)) + "\n"
        if runtime and (outcome := describe(runtime)):
            output += f"\n## Runtime\n\n{outcome[0]}\n"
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


def _print_runtime(console: Console, runtime: dict | None) -> None:
    if runtime and (outcome := describe(runtime)):
        line, good = outcome
        console.print(Text(line, style="green" if good else "yellow"))


def _changed(changes: Changes) -> list[str]:
    return [f"{label}: {name}" for label, names in changes.to_dict().items() for name in names]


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
    prepare_sdk: Annotated[
        bool,
        typer.Option(
            "--prepare",
            help="Explicitly run SDK preparation into a discarded temporary bundle. May execute trusted code and fetch declared remote WIT components; does not submit a job.",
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
            prepare_sdk=prepare_sdk,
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
            "--output",
            "-o",
            help="New output folder; with --plan-only, a new draft (model) or plan JSON file.",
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
        Path | None,
        typer.Option(
            help="Reviewed full plan (used unchanged) or composition draft (filled with --model-config)."
        ),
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
    dynamic: DynamicOption = None,
    auto_fix: AutoFixOption = None,
    allow_skill: AllowSkillOption = None,
    workspace: Annotated[
        Path | None, typer.Option(help="Read-only MirrorNeuron workspace for fresh discovery.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="Explicit SDK/catalog path configuration.")
    ] = None,
    plan_only: Annotated[
        bool,
        typer.Option(
            help="Save for review instead of scaffolding: a model brief saves its draft; other sources save the plan."
        ),
    ] = False,
    attempts: Annotated[
        int,
        typer.Option(
            min=1, max=5, help="Maximum model responses per stage, including validation repair."
        ),
    ] = 2,
    strict: Annotated[bool, typer.Option(help="Reject plans with verification warnings.")] = False,
    compile_sdk: Annotated[
        bool,
        typer.Option(
            "--compile",
            help="Compile trusted generated StepSpecs with the installed SDK before publication.",
        ),
    ] = False,
    prepare_sdk: Annotated[
        bool,
        typer.Option(
            "--prepare",
            help="Run SDK preparation into a discarded temporary bundle before publication. May execute trusted code and fetch declared remote WIT components; does not submit a job.",
        ),
    ] = False,
    python: Annotated[
        str | None,
        typer.Option(
            "--python", help="Python with matching SDK/components for --compile and --prepare."
        ),
    ] = None,
    no_import: NoImportOption = False,
    format: Annotated[
        Format, typer.Option("--format", "-f", help="Result report format.")
    ] = Format.text,
):
    """Compose, verify, and atomically write a new blueprint. Existing files are never overwritten."""
    try:
        composition = load_composition(plan) if plan else None
        resuming = isinstance(composition, CompositionDraft)
        sources = sum(bool(mode) for mode in (model_config, offline, plan, template))
        if sources != 1 and not (sources == 2 and resuming and model_config):
            raise SynapsyError(
                "Choose one creation source: --model-config, --offline, --plan, or --template"
                + (" (a full --plan is used unchanged)" if plan and model_config else "")
            )
        if resuming and not model_config:
            raise SynapsyError("A composition draft needs --model-config to fill it")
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
        options = AuthoringOptions(
            dynamic=dynamic, auto_fix=auto_fix, public_skills=allow_skill or []
        )
        if options != AuthoringOptions() and (plan or not model_config):
            raise SynapsyError(
                "--dynamic, --auto-fix and --allow-skill guide a new model composition; "
                "a reviewed --plan, --template or --offline recipe keeps its own settings"
            )
        if plan_only and (compile_sdk or prepare_sdk):
            raise SynapsyError(
                "--compile and --prepare apply to blueprint creation, not --plan-only"
            )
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
        draft = composition if resuming else None
        saved = "composition plan"
        runtime = None
        with (
            progress.status("Discovering and composing blueprint", spinner="dots", speed=1)
            if format == Format.text
            else _quiet_context()
        ) as spinner:

            def update(message: str) -> None:
                if spinner is not None:
                    spinner.update(message)

            client = model_client(load_model_config(model_config, model)) if model_config else None
            if isinstance(composition, BlueprintPlan):
                proposal = composition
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
                if draft is None:
                    draft = compose_draft(
                        brief,
                        client,
                        catalog,
                        attempts=attempts,
                        constraints={"id": identifier, "name": name, "tagline": tagline},
                        options=options,
                        progress=update,
                    )
                    if plan_only:
                        # Stage 1-3 review: save the draft before any plan is written.
                        with output.open("x", encoding="utf-8") as stream:
                            stream.write(json_text(draft.model_dump()))
                        proposal, saved = None, "composition draft"
                if saved != "composition draft":
                    proposal = fill_draft(
                        draft,
                        client,
                        catalog,
                        schemas=schemas,
                        attempts=attempts,
                        strict=strict,
                        progress=update,
                        scratch=output.parent,
                    )
            if proposal is None:
                result = None
            elif plan_only:
                result = validate_plan(proposal, catalog, schemas, scratch=output.parent)
                if not result.passes(strict):
                    raise CreationError("Plan failed verification; output was not created", result)
                with output.open("x", encoding="utf-8") as stream:
                    stream.write(json_text(proposal.model_dump()))
            else:
                saved = "blueprint"
                result = create_blueprint(
                    proposal,
                    output,
                    catalog=catalog,
                    schemas=schemas,
                    strict=strict,
                    compile_sdk=compile_sdk,
                    prepare_sdk=prepare_sdk,
                    runtime_python=python,
                    draft=draft,
                )
                update("Adding the blueprint to the runtime")
                runtime = add_to_runtime(output.absolute(), wanted=not no_import)
        if result is None:
            _emit_draft(draft, output, format)
        else:
            _emit(result, format, runtime=runtime)
        if format == Format.text:
            progress.print(Text(f"Saved {saved}: {output.absolute()}", style="green"))
            _print_runtime(progress, runtime)
    except CreationError as exc:
        if exc.report:
            _emit(exc.report, format)
            if format != Format.json:
                _console(True).print(Text(str(exc), style="red"))
            raise typer.Exit(1) from exc
        _error(exc, format)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, format)


@app.command()
def update(
    blueprint: Annotated[Path, typer.Argument(help="Existing blueprint folder to update.")],
    request: Annotated[str | None, typer.Argument(help="What to change. Quote it.")] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the result to this new folder and leave the blueprint as it is; "
            "with --plan-only, a new draft or change JSON file.",
        ),
    ] = None,
    model_config: Annotated[
        Path | None, typer.Option(help="Model config in mn-system-tests/OpenCode provider format.")
    ] = None,
    model: Annotated[
        str | None, typer.Option(help="Select provider/model-id from a multi-model config.")
    ] = None,
    plan: Annotated[
        Path | None,
        typer.Option(
            help="Reviewed update draft (carried out with --model-config) or saved change (used unchanged)."
        ),
    ] = None,
    request_file: Annotated[
        Path | None, typer.Option(help="Read a longer UTF-8 request from a file.")
    ] = None,
    evidence: EvidenceOption = None,
    identifier: Annotated[str | None, typer.Option("--id", help="New package identity.")] = None,
    name: Annotated[str | None, typer.Option(help="New display name.")] = None,
    tagline: Annotated[str | None, typer.Option(help="New purpose, 1–80 characters.")] = None,
    dynamic: DynamicOption = None,
    auto_fix: AutoFixOption = None,
    allow_skill: AllowSkillOption = None,
    workspace: Annotated[
        Path | None, typer.Option(help="Read-only MirrorNeuron workspace for fresh discovery.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="Explicit SDK/catalog path configuration.")
    ] = None,
    plan_only: Annotated[
        bool,
        typer.Option(
            help="Save for review and leave the blueprint as it is: a request saves its draft, a draft saves its change."
        ),
    ] = False,
    attempts: Annotated[
        int, typer.Option(min=1, max=5, help="Maximum model responses per stage.")
    ] = 2,
    strict: Annotated[bool, typer.Option(help="Reject updates with warnings.")] = False,
    compile_sdk: Annotated[
        bool, typer.Option("--compile", help="Compile the trusted result before it is written.")
    ] = False,
    prepare_sdk: Annotated[
        bool, typer.Option("--prepare", help="Also run SDK preparation, then discard its bundle.")
    ] = False,
    python: Annotated[
        str | None, typer.Option("--python", help="Python with the SDK for --compile/--prepare.")
    ] = None,
    no_import: NoImportOption = False,
    format: Annotated[
        Format, typer.Option("--format", "-f", help="Result report format.")
    ] = Format.text,
):
    """Change an existing blueprint. The result is verified first; only changed files are written."""
    try:
        proposal = load_update(plan) if plan else None
        if request and request_file:
            raise SynapsyError("Use a positional request or --request-file, not both")
        request = read_text(request_file) if request_file else request
        constraints = {
            key: value
            for key, value in {"id": identifier, "name": name, "tagline": tagline}.items()
            if value is not None
        }
        options = AuthoringOptions(
            dynamic=dynamic, auto_fix=auto_fix, public_skills=allow_skill or []
        )
        if plan and (request or constraints or options != AuthoringOptions()):
            raise SynapsyError(
                "A reviewed --plan is used unchanged; edit it to change the request or its options"
            )
        if not plan and not (request and request.strip()):
            raise SynapsyError("Say what to change, or pass a saved --plan")
        if isinstance(proposal, BlueprintChange):
            if evidence:
                raise SynapsyError("--evidence does not apply to a saved change")
            if model_config or plan_only:
                raise SynapsyError(
                    "A saved change is applied without a model; omit --model-config and --plan-only"
                )
        elif not model_config:
            raise SynapsyError(
                "Composing an update needs --model-config. "
                "To use your coding agent's own model, run: synapsy agent update"
            )
        if model and not model_config:
            raise SynapsyError("--model requires --model-config")
        if plan_only and (compile_sdk or prepare_sdk):
            raise SynapsyError("--compile and --prepare do not apply to --plan-only")
        proof = load_evidence(evidence) if evidence else None
        source = blueprint.expanduser().absolute()
        base = snapshot(source)
        output = output.expanduser().absolute() if output else None
        if plan_only and not output:
            raise SynapsyError("--plan-only needs --output for the file to save")
        if output:
            check_output(output, source)
        catalog = load_catalog(workspace, catalog_config)
        schemas = SchemaBundle(catalog.sdk_root)
        progress = _console(True)
        with (
            progress.status("Reading the blueprint", spinner="dots", speed=1)
            if format == Format.text
            else _quiet_context()
        ) as spinner:

            def note(message: str) -> None:
                if spinner is not None:
                    spinner.update(message)

            client = model_client(load_model_config(model_config, model)) if model_config else None
            draft = proposal if isinstance(proposal, UpdateDraft) else None
            change = proposal if isinstance(proposal, BlueprintChange) else None
            if proposal is None:
                draft = compose_update_draft(
                    source,
                    request.strip(),
                    client,
                    catalog,
                    schemas,
                    attempts=attempts,
                    options=options,
                    constraints=constraints,
                    evidence=proof,
                    progress=note,
                )
            if plan_only and proposal is None:
                saved, result = draft, None
            else:
                if change is None:
                    change = compose_change(
                        source,
                        draft,
                        client,
                        catalog,
                        schemas,
                        attempts=attempts,
                        strict=strict,
                        evidence=proof,
                        progress=note,
                    )
                saved = change if plan_only else None
                result = _apply_update(
                    source,
                    base,
                    change,
                    draft,
                    output,
                    catalog,
                    schemas,
                    strict=strict,
                    write=not plan_only,
                    compile_sdk=compile_sdk,
                    prepare_sdk=prepare_sdk,
                    runtime_python=python,
                )
            runtime = None
            if saved is not None:
                with output.open("x", encoding="utf-8") as stream:
                    stream.write(json_text(saved.model_dump(exclude_unset=saved is change)))
            else:
                note("Adding the blueprint to the runtime")
                runtime = add_to_runtime(output or source, wanted=not no_import)
        if result is None:
            _emit_draft(draft, output, format)
        else:
            report, changes = result
            _emit(report, format, show_files=False, changes=changes, runtime=runtime)
            if format == Format.text:
                for line in _changed(changes):
                    _console().print(Text(line))
                if "loosened" in report.metrics:
                    _console().print(Text(NEXT_STEP))
        if format == Format.text:
            if saved is not None:
                done = f"Saved for review: {output}"
            else:
                done = f"Wrote {output}" if output else f"Updated {source}"
            progress.print(Text(done, style="green"))
            _print_runtime(progress, runtime)
    except CreationError as exc:
        if exc.report:
            _emit(exc.report, format, show_files=False)
            if format != Format.json:
                _console(True).print(Text(str(exc), style="red"))
            raise typer.Exit(1) from exc
        _error(exc, format)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, format)


def _apply_update(
    source: Path,
    base: dict[str, str],
    change: BlueprintChange,
    draft: UpdateDraft | None,
    output: Path | None,
    catalog,
    schemas: SchemaBundle,
    *,
    strict: bool,
    write: bool,
    **sdk_options,
) -> tuple[VerificationReport, Changes]:
    """Apply a change to a private copy, verify it and, unless it is only a plan, write it."""
    if change.base and change.base != version_of(base):
        raise SynapsyError(
            "The blueprint is not the version this change was made for; compose the update again"
        )
    with tempfile.TemporaryDirectory(prefix="synapsy-update-") as directory:
        edited = Path(directory) / "blueprint"
        if copy_package(source, edited) != base:
            raise SynapsyError("The blueprint changed while it was read; run the update again")
        apply_change(change, edited)
        changes, feedback, report = review_edits(
            edited, source, base, draft, catalog, schemas, strict=strict, **sdk_options
        )
        if changes is None:
            if report is None or report.passes(strict):
                raise SynapsyError("The change does not fit this blueprint: " + feedback)
            raise CreationError("The update failed verification; nothing was written", report)
        report.blueprint = str(source)
        if write:
            publish_update(
                edited,
                source,
                base,
                changes,
                report,
                request=draft.request if draft else change.summary,
                catalog=catalog,
                schemas=schemas,
                draft=draft,
                output=output,
            )
    return report, changes


def _emit_draft(draft: Proposal, output: Path, format: Format) -> None:
    """Show a saved draft for review: what was reused, why, and the proposed steps."""
    if format == Format.json:
        typer.echo(
            json_text({"valid": True, "draft": draft.model_dump(), "path": str(output)}), nl=False
        )
        return
    if isinstance(draft, UpdateDraft):
        lines = [f"# Update draft: {draft.summary}", "", "## Files", ""]
        lines += [f"- {item.action} `{item.path}`: {item.reason}" for item in draft.files]
        lines += ["", "## Removed steps", "", "- " + (", ".join(draft.removed_steps) or "none")]
        lines += ["", "## Added components", ""]
    else:
        lines = [f"# Composition draft: {draft.problem.summary}", "", "## Selections", ""]
    lines += [f"- {item.kind} `{item.reference}`: {item.reason}" for item in draft.selections]
    lines += ["", "## Topology", ""]
    for step in draft.topology.steps:
        after = f" after {', '.join(step.needs)}" if step.needs else ""
        uses = f" `{step.uses}`" if step.uses else ""
        lines.append(f"- `{step.id}` ({step.implementation}{uses}){after}: {step.purpose}")
    dynamic, auto_fix = draft.topology.dynamic, draft.topology.auto_fix
    lines += ["", "## Run-time changes", ""]
    lines.append(f"- Dynamic steps: {dynamic.reason if dynamic else 'off; the graph is fixed'}")
    for template in dynamic.templates if dynamic else []:
        lines.append(f"  - `{template.id}`: {template.purpose}")
    repair = f"{', '.join(auto_fix.actions)}; {auto_fix.reason}" if auto_fix else "off"
    lines.append(f"- Auto-fix: {repair}")
    text = "\n".join(lines) + "\n"
    if format == Format.markdown:
        typer.echo(text, nl=False)
    else:
        _console().print(text, markup=False)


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
    kind: Annotated[str | None, typer.Option(help="Filter by " + ", ".join(KINDS) + ".")] = None,
    search: Annotated[
        str | None, typer.Option(help="List only entries matching a problem brief, best first.")
    ] = None,
    format: Annotated[Format, typer.Option("--format", "-f")] = Format.text,
):
    """Discover current building blocks and their versions without modifying the runtime."""
    try:
        if kind and kind not in KINDS:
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


agent_app = typer.Typer(
    help="Compose with the model of the agent you are using, such as Codex or Claude. "
    "Prints one JSON object that says what to read, what to write and what to run next.",
    no_args_is_help=True,
)
app.add_typer(agent_app, name="agent")


@agent_app.command("start")
def agent_start(
    brief: Annotated[str | None, typer.Argument(help="Problem to solve.")] = None,
    output: Annotated[Path, typer.Option("--output", "-o", help="New blueprint folder.")] = ...,
    session: Annotated[
        Path | None,
        typer.Option(help="New working folder; by default <output>.synapsy-session."),
    ] = None,
    brief_file: Annotated[Path | None, typer.Option(help="Read a longer brief.")] = None,
    identifier: Annotated[
        str | None, typer.Option("--id", help="Blueprint package identity.")
    ] = None,
    name: Annotated[str | None, typer.Option(help="Display name.")] = None,
    tagline: Annotated[str | None, typer.Option(help="Purpose in 1–80 characters.")] = None,
    dynamic: DynamicOption = None,
    auto_fix: AutoFixOption = None,
    allow_skill: AllowSkillOption = None,
    workspace: Annotated[
        Path | None, typer.Option(help="Read-only MirrorNeuron workspace.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="Explicit SDK/catalog path configuration.")
    ] = None,
    attempts: Annotated[
        int, typer.Option(min=1, max=20, help="Maximum submissions per stage.")
    ] = 5,
    strict: Annotated[bool, typer.Option(help="Reject plans with warnings.")] = False,
    no_import: NoImportOption = False,
):
    """Start a session. No provider key is needed and no model is called."""
    try:
        if bool(brief) == bool(brief_file):
            raise SynapsyError("Provide a brief or --brief-file")
        brief = read_text(brief_file) if brief_file else brief
        output = output.expanduser().absolute()
        constraints = {"id": identifier, "name": name, "tagline": tagline}
        state = agent.Session(
            brief=brief.strip(),
            output=str(output),
            constraints={key: value for key, value in constraints.items() if value is not None},
            options=AuthoringOptions(
                dynamic=dynamic, auto_fix=auto_fix, public_skills=allow_skill or []
            ),
            workspace=str(workspace.expanduser().absolute()) if workspace else None,
            catalog_config=str(catalog_config.expanduser().absolute()) if catalog_config else None,
            strict=strict,
            max_attempts=attempts,
            runtime_import=not no_import,
        )
        folder = session or output.with_name(output.name + ".synapsy-session")
        typer.echo(json_text(agent.start(state, folder)), nl=False)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, Format.json)


def _free_session(blueprint: Path) -> Path:
    """A blueprint is updated many times, so an earlier session does not block the next."""
    first = blueprint.with_name(blueprint.name + ".synapsy-session")
    numbered = (first.with_name(f"{first.name}-{index}") for index in count(2))
    return next(folder for folder in chain([first], numbered) if not folder.exists())


@agent_app.command("update")
def agent_update(
    blueprint: Annotated[Path, typer.Argument(help="Existing blueprint folder to update.")],
    request: Annotated[str | None, typer.Argument(help="What to change.")] = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Write the result to this new folder and leave the blueprint as it is.",
        ),
    ] = None,
    session: Annotated[
        Path | None,
        typer.Option(
            help="New working folder; by default <blueprint>.synapsy-session, numbered if it exists."
        ),
    ] = None,
    request_file: Annotated[Path | None, typer.Option(help="Read a longer request.")] = None,
    evidence: EvidenceOption = None,
    identifier: Annotated[str | None, typer.Option("--id", help="New package identity.")] = None,
    name: Annotated[str | None, typer.Option(help="New display name.")] = None,
    tagline: Annotated[str | None, typer.Option(help="New purpose, 1–80 characters.")] = None,
    dynamic: DynamicOption = None,
    auto_fix: AutoFixOption = None,
    allow_skill: AllowSkillOption = None,
    workspace: Annotated[
        Path | None, typer.Option(help="Read-only MirrorNeuron workspace.")
    ] = None,
    catalog_config: Annotated[
        Path | None, typer.Option(help="Explicit SDK/catalog path configuration.")
    ] = None,
    attempts: Annotated[
        int, typer.Option(min=1, max=20, help="Maximum submissions per stage.")
    ] = 5,
    strict: Annotated[bool, typer.Option(help="Reject updates with warnings.")] = False,
    no_import: NoImportOption = False,
):
    """Start an update of an existing blueprint. You edit a copy; submit checks and applies it."""
    try:
        if bool(request) == bool(request_file):
            raise SynapsyError("Provide a request or --request-file")
        request = read_text(request_file) if request_file else request
        source = blueprint.expanduser().absolute()
        output = output.expanduser().absolute() if output else source
        constraints = {"id": identifier, "name": name, "tagline": tagline}
        state = agent.Session(
            brief=request.strip(),
            source=str(source),
            output=str(output),
            constraints={key: value for key, value in constraints.items() if value is not None},
            options=AuthoringOptions(
                dynamic=dynamic, auto_fix=auto_fix, public_skills=allow_skill or []
            ),
            workspace=str(workspace.expanduser().absolute()) if workspace else None,
            catalog_config=str(catalog_config.expanduser().absolute()) if catalog_config else None,
            strict=strict,
            max_attempts=attempts,
            runtime_import=not no_import,
            evidence=load_evidence(evidence) if evidence else None,
        )
        folder = session or _free_session(output)
        typer.echo(json_text(agent.start_update(state, folder)), nl=False)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, Format.json)


@agent_app.command("submit")
def agent_submit(
    session: Annotated[
        Path, typer.Argument(help="Session folder from agent start or agent update.")
    ],
    compile_sdk: Annotated[
        bool,
        typer.Option("--compile", help="Also compile with the SDK. May execute generated code."),
    ] = False,
    prepare_sdk: Annotated[
        bool,
        typer.Option("--prepare", help="Also run SDK preparation, then discard its bundle."),
    ] = False,
    python: Annotated[
        str | None, typer.Option("--python", help="Python with the SDK for --compile/--prepare.")
    ] = None,
):
    """Check the current answer. Exit code 1 means it needs the listed corrections."""
    try:
        result = agent.submit(
            session, compile_sdk=compile_sdk, prepare_sdk=prepare_sdk, runtime_python=python
        )
        typer.echo(json_text(result), nl=False)
    except (SynapsyError, OSError, ValidationError) as exc:
        _error(exc, Format.json)
    raise typer.Exit(1 if result["status"].startswith("correct_") else 0)


@app.command("setup")
def setup_command(
    agent_name: Annotated[
        list[str] | None,
        typer.Option("--agent", help="claude or codex; repeat for both. Default: both."),
    ] = None,
    check: Annotated[bool, typer.Option("--check", help="Report only; change nothing.")] = False,
    format: Annotated[Format, typer.Option("--format", "-f")] = Format.text,
):
    """Install the Synapsy skill for Claude Code and Codex. Edited copies are left alone."""
    try:
        result = setup(agent_name or list(AGENTS), check=check)
        if format == Format.json:
            typer.echo(json_text(result), nl=False)
        else:
            for name, item in result["agents"].items():
                typer.echo(f"{name}: {item['status']} ({item['path']})")
            if not result["command"]:
                typer.echo("synapsy is not on PATH, so agents cannot run it yet.")
    except (SynapsyError, OSError) as exc:
        _error(exc, format)
    raise typer.Exit(0 if result["ready"] else 1)


def main():
    app()
