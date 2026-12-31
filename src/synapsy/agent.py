"""Compose with the host agent's own model through a folder of ordinary files.

An agent such as Codex or Claude starts a session, reads its TASK.md, writes one JSON
answer and submits it. Synapsy makes no model call and needs no provider key: it builds
the same requests and applies the same checks as composition with a configured model.
An update session gives the agent a working copy of the blueprint to edit instead.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .catalog import Catalog, load_catalog
from .create import (
    CreationError,
    ModelRequest,
    create_blueprint,
    draft_request,
    parse_draft,
    plan_request,
    review_draft,
    review_plan,
)
from .io import (
    SynapsyError,
    json_document,
    json_text,
    package_files,
    package_path,
    parse_json,
    read_json,
    read_text,
)
from .models import AuthoringOptions, UpdateDraft, VerificationReport
from .runtime import add_to_runtime
from .schemas import SchemaBundle
from .update import (
    compare,
    copy_package,
    edit_request,
    publish_update,
    review_edits,
    review_update_draft,
    snapshot,
    update_draft_request,
)
from .update.improvement import NEXT_STEP
from .update.publication import check_output

ANSWERS = {"draft": "draft.json", "plan": "plan.json"}
WORKING_COPY = "blueprint"


class Session(BaseModel):
    """State between commands. Paths are absolute so any later folder works."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_version: Literal["synapsy.session.v1"] = "synapsy.session.v1"
    stage: Literal["draft", "plan", "created", "edit", "updated"] = "draft"
    brief: str = Field(min_length=1)
    output: str
    constraints: dict[str, str] = Field(default_factory=dict)
    options: AuthoringOptions = Field(default_factory=AuthoringOptions)
    workspace: str | None = None
    catalog_config: str | None = None
    strict: bool = False
    max_attempts: int = Field(default=5, ge=1, le=20)
    attempts: int = 0
    # Add the finished blueprint to an installed runtime.
    runtime_import: bool = True
    # How the agent submits, when it is not through this package's own command.
    submit_command: str | None = None
    # Set for an update: the existing blueprint, and its files when the session started.
    source: str | None = None
    base: dict[str, str] = Field(default_factory=dict)
    # Set to improve a policy from earlier runs; nothing else may change then.
    evidence: dict | None = None

    def catalog(self) -> Catalog:
        return load_catalog(
            Path(self.workspace) if self.workspace else None,
            Path(self.catalog_config) if self.catalog_config else None,
        )


def start(session: Session, folder: Path) -> dict:
    """Write the first request into a new session folder."""
    folder = folder.expanduser().absolute()
    output = Path(session.output)
    if output.exists() or output.is_symlink():
        raise SynapsyError("Output already exists; choose a new path")
    if not output.parent.is_dir():
        raise SynapsyError("Output parent directory must exist")
    if folder == output or folder.is_relative_to(output):
        raise SynapsyError("Keep the session folder outside the new blueprint")
    request = draft_request(
        session.brief,
        session.catalog(),
        options=session.options,
        constraints=session.constraints,
    )
    _create_folder(folder)
    return _ask(session, folder, request)


def start_update(session: Session, folder: Path) -> dict:
    """Copy an existing blueprint into a new session folder and write the first request."""
    folder = folder.expanduser().absolute()
    source, output = Path(session.source), Path(session.output)
    if source.is_symlink() or not source.is_dir():
        raise SynapsyError(f"Not a blueprint folder: {source}")
    if output != source:
        check_output(output, source)
    for blueprint in (source, output):
        if folder.resolve().is_relative_to(blueprint.resolve()):
            raise SynapsyError("Keep the session folder outside the blueprint")
    catalog = session.catalog()
    request = update_draft_request(
        source,
        session.brief,
        catalog,
        SchemaBundle(catalog.sdk_root),
        options=session.options,
        constraints=session.constraints,
        evidence=session.evidence,
    )
    _create_folder(folder)
    session.base = copy_package(source, folder / WORKING_COPY)
    return _ask(session, folder, request)


def _create_folder(folder: Path) -> None:
    try:
        folder.mkdir()
    except FileExistsError as exc:
        raise SynapsyError(f"Session folder already exists: {folder}") from exc
    except OSError as exc:
        raise SynapsyError(f"Cannot create the session folder: {folder}") from exc


def submit(
    folder: Path,
    *,
    compile_sdk: bool = False,
    prepare_sdk: bool = False,
    runtime_python: str | None = None,
) -> dict:
    """Check the current answer, then move to the next stage or list what to correct."""
    folder = folder.expanduser().absolute()
    session = _load(folder)
    if session.stage == "created":
        raise SynapsyError(f"This session already created {session.output}")
    if session.stage == "updated":
        raise SynapsyError(f"This session already updated {session.output}")
    if session.attempts >= session.max_attempts:
        raise SynapsyError(
            f"No valid {session.stage} after {session.attempts} submissions. "
            "Review the last feedback with the user, then start a new session"
        )
    answer = _answer(session, folder)
    if answer.is_symlink() or not (
        answer.is_dir() if session.stage == "edit" else answer.is_file()
    ):
        raise SynapsyError(f"Write {answer} before submitting")
    if session.source and compare(session.base, snapshot(Path(session.source))):
        raise SynapsyError(
            f"{session.source} changed after this session started, and nothing was written. "
            "Start a new session"
        )
    session.attempts += 1
    _save(session, folder)
    catalog = session.catalog()
    sdk_options = {
        "compile_sdk": compile_sdk,
        "prepare_sdk": prepare_sdk,
        "runtime_python": runtime_python,
    }
    try:
        if session.stage == "draft":
            submit_draft = _submit_update_draft if session.source else _submit_draft
            return submit_draft(session, folder, answer, catalog)
        submit_result = _submit_edits if session.stage == "edit" else _submit_plan
        result = submit_result(session, folder, answer, catalog, **sdk_options)
    except CreationError as exc:
        findings = [item.__dict__ for item in exc.report.findings] if exc.report else []
        return _correct(session, folder, {"error": str(exc), "findings": findings})
    except SynapsyError as exc:
        return _correct(session, folder, {"error": str(exc)})
    if session.stage in ("created", "updated"):
        result["runtime"] = add_to_runtime(Path(session.output), wanted=session.runtime_import)
    return result


def _submit_draft(session: Session, folder: Path, answer: Path, catalog: Catalog) -> dict:
    draft, feedback = review_draft(
        read_text(answer),
        session.brief,
        catalog,
        options=session.options,
        constraints=session.constraints,
    )
    if draft is None:
        return _correct(session, folder, parse_json(feedback))
    request = plan_request(draft, catalog, SchemaBundle(catalog.sdk_root))
    # Keep the accepted draft, with the user's own values, for the next stage.
    (folder / "accepted-draft.json").write_text(json_text(draft.model_dump()), encoding="utf-8")
    session.stage, session.attempts = "plan", 0
    return {**_ask(session, folder, request), "accepted": "draft"}


def _submit_plan(
    session: Session, folder: Path, answer: Path, catalog: Catalog, **sdk_options
) -> dict:
    schemas = SchemaBundle(catalog.sdk_root)
    draft = parse_draft(read_text(folder / "accepted-draft.json"))
    plan, feedback, _ = review_plan(
        _with_files(read_text(answer), folder / "files"),
        draft,
        catalog,
        schemas,
        strict=session.strict,
        scratch=folder,
    )
    if plan is None:
        return _correct(session, folder, parse_json(feedback))
    report = create_blueprint(
        plan,
        Path(session.output),
        catalog=catalog,
        schemas=schemas,
        strict=session.strict,
        draft=draft,
        **sdk_options,
    )
    _finish(session, folder, "created")
    return {"status": "created", "blueprint": session.output, **_outcome(report)}


def _finish(session: Session, folder: Path, stage: str) -> None:
    session.stage = stage
    _save(session, folder)
    (folder / "TASK.md").write_text(
        f"# Done\n\nSynapsy {stage} and verified {session.output}\n", encoding="utf-8"
    )


def _outcome(report: VerificationReport) -> dict:
    return {
        "summary": report.to_dict()["summary"],
        "checks": report.checks,
        "warnings": [item.message for item in report.findings if item.severity == "warning"],
    }


def _submit_update_draft(session: Session, folder: Path, answer: Path, catalog: Catalog) -> dict:
    source = Path(session.source)
    draft, feedback = review_update_draft(
        read_text(answer),
        source,
        session.brief,
        catalog,
        options=session.options,
        constraints=session.constraints,
        improves_policy=session.evidence is not None,
    )
    if draft is None:
        return _correct(session, folder, parse_json(feedback))
    schemas = SchemaBundle(catalog.sdk_root)
    request = edit_request(draft, source, catalog, schemas, session.evidence)
    (folder / "accepted-draft.json").write_text(json_text(draft.model_dump()), encoding="utf-8")
    session.stage, session.attempts = "edit", 0
    return {**_ask(session, folder, request), "accepted": "draft"}


def _submit_edits(
    session: Session, folder: Path, answer: Path, catalog: Catalog, **sdk_options
) -> dict:
    schemas = SchemaBundle(catalog.sdk_root)
    draft = UpdateDraft.model_validate(read_json(folder / "accepted-draft.json"))
    source, output = Path(session.source), Path(session.output)
    changes, feedback, report = review_edits(
        answer,
        source,
        session.base,
        draft,
        catalog,
        schemas,
        strict=session.strict,
        **sdk_options,
    )
    if changes is None:
        return _correct(session, folder, parse_json(feedback))
    publish_update(
        answer,
        source,
        session.base,
        changes,
        report,
        request=session.brief,
        catalog=catalog,
        schemas=schemas,
        draft=draft,
        output=None if output == source else output,
    )
    planned = {item.path for item in draft.files}
    files = changes.to_dict()
    result = {
        "status": "updated",
        "blueprint": session.output,
        "files": files,
        "not_in_draft": sorted(set(files["added"] + files["changed"]) - planned),
        **_outcome(report),
    }
    if "loosened" in report.metrics:
        result["loosened"] = report.metrics["loosened"]
        result["next"] = NEXT_STEP
    if output == source and (changes.changed or changes.removed):
        result["previous_files"] = str(source / ".synapsy/previous/files")
    _finish(session, folder, "updated")
    return result


def _with_files(text: str, folder: Path) -> str:
    """Merge ordinary files from ``files/`` into the plan, so code needs no JSON escaping."""
    plan = parse_json(json_document(text))
    if not folder.is_dir() or folder.is_symlink():
        return text
    written = {}
    for file in package_files(folder):
        relative = file.relative_to(folder).as_posix()
        written[relative] = read_text(package_path(folder, relative))
    if not isinstance(plan, dict) or not isinstance(plan.get("files", {}), dict):
        return text
    repeated = sorted(set(written) & set(plan.get("files", {})))
    if repeated:
        raise SynapsyError(
            "Keep each file either in plan.json or in files/, not both: " + ", ".join(repeated)
        )
    return json_text({**plan, "files": {**plan.get("files", {}), **written}})


def _ask(session: Session, folder: Path, request: ModelRequest) -> dict:
    """Write one stage's request: the task, and its context as separate files."""
    context = folder / f"{session.stage}-context"
    context.mkdir()
    subject = "the request" if session.source else "the brief"
    names = {"input": "input.json"}
    (context / "input.json").write_text(json_text(request.input), encoding="utf-8")
    for title, value in request.context.items():
        names[title] = title.lower().replace(" ", "-") + ".json"
        (context / names[title]).write_text(json_text(value), encoding="utf-8")
    answer = _answer(session, folder)
    command = _submit_command(session, folder)
    listed = "\n".join(
        f"- `{context.name}/{name}`: {f'{subject} and what the user allows' if title == 'input' else title.lower()}"
        for title, name in names.items()
    )
    files = (
        "\nWrite domain code, prompts, examples and tests as ordinary files under `files/`, at "
        "their package paths (for example `files/payloads/domain/review.py`), and leave them out "
        "of the plan's `files`. Synapsy adds them to the plan.\n"
        if session.stage == "plan"
        else ""
    )
    if session.stage == "edit":
        task = (
            f"# Edit the working copy\n\nEdit the files in `{answer.name}/`, a complete copy of "
            f"the blueprint, as the accepted draft says. Run its offline tests there, then run "
            f"`{command}`. Do not edit the original blueprint: Synapsy checks the copy and then "
            f"applies only the files you changed. If Synapsy lists problems, correct the copy and "
            f"submit again (at most {session.max_attempts} times). Folders named build, dist or "
            f"node_modules, caches and hidden folders are not part of a blueprint.\n"
        )
    else:
        task = (
            f"# Write {answer.name}\n\n"
            f"Write the JSON object described below to `{answer.name}` in this folder, "
            f"then run `{command}`. If Synapsy lists problems, correct the same file and submit "
            f"again (at most {session.max_attempts} times).\n{files}"
        )
    if session.source and session.stage == "draft":
        task += f"\nRead the blueprint's own files in `{WORKING_COPY}/`; do not edit them yet.\n"
    (folder / "TASK.md").write_text(
        f"{task}\nContext:\n\n{listed}\n\n## Instructions\n\n{request.instructions}",
        encoding="utf-8",
    )
    _save(session, folder)
    return {
        "status": "edit_blueprint" if session.stage == "edit" else f"write_{session.stage}",
        "session": str(folder),
        "read": [
            str(folder / "TASK.md"),
            *(str(context / name) for name in names.values()),
        ],
        "write": str(answer),
        "then": command,
    }


def _submit_command(session: Session, folder: Path) -> str:
    return session.submit_command or shlex.join(["synapsy", "agent", "submit", str(folder)])


def _answer(session: Session, folder: Path) -> Path:
    return folder / (WORKING_COPY if session.stage == "edit" else ANSWERS[session.stage])


def _correct(session: Session, folder: Path, problems: dict) -> dict:
    return {
        "status": f"correct_{'blueprint' if session.stage == 'edit' else session.stage}",
        "session": str(folder),
        "write": str(_answer(session, folder)),
        "attempts_left": session.max_attempts - session.attempts,
        "problems": problems,
        "then": _submit_command(session, folder),
    }


def _load(folder: Path) -> Session:
    path = folder / "session.json"
    if not path.is_file():
        raise SynapsyError(f"Not a Synapsy session folder: {folder}")
    return Session.model_validate(read_json(path))


def _save(session: Session, folder: Path) -> None:
    (folder / "session.json").write_text(json_text(session.model_dump()), encoding="utf-8")
