"""Compose with the host agent's own model through a folder of ordinary files.

An agent such as Codex or Claude starts a session, reads its TASK.md, writes one JSON
answer and submits it. Synapsy makes no model call and needs no provider key: it builds
the same requests and applies the same checks as composition with a configured model.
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
from .models import AuthoringOptions
from .schemas import SchemaBundle

ANSWERS = {"draft": "draft.json", "plan": "plan.json"}


class Session(BaseModel):
    """State between commands. Paths are absolute so any later folder works."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_version: Literal["synapsy.session.v1"] = "synapsy.session.v1"
    stage: Literal["draft", "plan", "created"] = "draft"
    brief: str = Field(min_length=1)
    output: str
    constraints: dict[str, str] = Field(default_factory=dict)
    options: AuthoringOptions = Field(default_factory=AuthoringOptions)
    workspace: str | None = None
    catalog_config: str | None = None
    strict: bool = False
    max_attempts: int = Field(default=5, ge=1, le=20)
    attempts: int = 0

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
    try:
        folder.mkdir()
    except FileExistsError as exc:
        raise SynapsyError(f"Session folder already exists: {folder}") from exc
    except OSError as exc:
        raise SynapsyError(f"Cannot create the session folder: {folder}") from exc
    return _ask(session, folder, request)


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
    if session.attempts >= session.max_attempts:
        raise SynapsyError(
            f"No valid {session.stage} after {session.attempts} submissions. "
            "Review the last feedback with the user, then start a new session"
        )
    answer = folder / ANSWERS[session.stage]
    if not answer.is_file() or answer.is_symlink():
        raise SynapsyError(f"Write {answer} before submitting")
    session.attempts += 1
    _save(session, folder)
    catalog = session.catalog()
    try:
        if session.stage == "draft":
            return _submit_draft(session, folder, answer, catalog)
        return _submit_plan(
            session,
            folder,
            answer,
            catalog,
            compile_sdk=compile_sdk,
            prepare_sdk=prepare_sdk,
            runtime_python=runtime_python,
        )
    except CreationError as exc:
        findings = [item.__dict__ for item in exc.report.findings] if exc.report else []
        return _correct(session, folder, {"error": str(exc), "findings": findings})
    except SynapsyError as exc:
        return _correct(session, folder, {"error": str(exc)})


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
    session.stage = "created"
    _save(session, folder)
    (folder / "TASK.md").write_text(
        f"# Done\n\nSynapsy created and verified {session.output}\n", encoding="utf-8"
    )
    return {
        "status": "created",
        "blueprint": session.output,
        "summary": report.to_dict()["summary"],
        "checks": report.checks,
        "warnings": [item.message for item in report.findings if item.severity == "warning"],
    }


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
    names = {"input": "input.json"}
    (context / "input.json").write_text(json_text(request.input), encoding="utf-8")
    for title, value in request.context.items():
        names[title] = title.lower().replace(" ", "-") + ".json"
        (context / names[title]).write_text(json_text(value), encoding="utf-8")
    answer = folder / ANSWERS[session.stage]
    command = shlex.join(["synapsy", "agent", "submit", str(folder)])
    listed = "\n".join(
        f"- `{context.name}/{name}`: {'the brief and what the user allows' if title == 'input' else title.lower()}"
        for title, name in names.items()
    )
    files = (
        "\nWrite domain code, prompts, examples and tests as ordinary files under `files/`, at "
        "their package paths (for example `files/payloads/domain/review.py`), and leave them out "
        "of the plan's `files`. Synapsy adds them to the plan.\n"
        if session.stage == "plan"
        else ""
    )
    (folder / "TASK.md").write_text(
        f"# Write {answer.name}\n\n"
        f"Write the JSON object described below to `{answer.name}` in this folder, "
        f"then run `{command}`. If Synapsy lists problems, correct the same file and submit "
        f"again (at most {session.max_attempts} times).\n{files}\n"
        f"Context:\n\n{listed}\n\n## Instructions\n\n{request.instructions}",
        encoding="utf-8",
    )
    _save(session, folder)
    return {
        "status": f"write_{session.stage}",
        "session": str(folder),
        "read": [
            str(folder / "TASK.md"),
            *(str(context / name) for name in names.values()),
        ],
        "write": str(answer),
        "then": command,
    }


def _correct(session: Session, folder: Path, problems: dict) -> dict:
    return {
        "status": f"correct_{session.stage}",
        "session": str(folder),
        "write": str(folder / ANSWERS[session.stage]),
        "attempts_left": session.max_attempts - session.attempts,
        "problems": problems,
        "then": shlex.join(["synapsy", "agent", "submit", str(folder)]),
    }


def _load(folder: Path) -> Session:
    path = folder / "session.json"
    if not path.is_file():
        raise SynapsyError(f"Not a Synapsy session folder: {folder}")
    return Session.model_validate(read_json(path))


def _save(session: Session, folder: Path) -> None:
    (folder / "session.json").write_text(json_text(session.model_dump()), encoding="utf-8")
