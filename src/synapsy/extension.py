"""Synapsy as an extension of the MirrorNeuron runtime.

The runtime's native service runs ``python -I -m synapsy.extension`` once for each request:
one JSON object on stdin, one on stdout. The person's agent may be on another computer, so
files travel inside the request and the reply, and no reply names a path of this machine. The
service chooses the session folder and adds a finished blueprint to the runtime.
"""

from __future__ import annotations

import base64
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import __version__, agent
from .catalog import KINDS, load_catalog
from .io import SynapsyError, package_files, package_path, parse_json, read_json
from .models import AuthoringOptions
from .skill_setup import skill_files
from .verify import verify_blueprint

SESSION = "session"
SOURCE = "source"
OUTPUT = "output"
SUBMIT = "mn synapse submit ."


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class File(Strict):
    """A package-relative file: UTF-8 ``text``, or ``base64`` for anything else."""

    path: str
    text: str | None = None
    base64: str | None = None
    executable: bool = False


class Start(Strict):
    brief: str = Field(min_length=1, pattern=r"\S")
    id: str | None = None
    name: str | None = None
    tagline: str | None = None
    options: AuthoringOptions = Field(default_factory=AuthoringOptions)
    strict: bool = False
    attempts: int = Field(default=5, ge=1, le=20)


class Submit(Strict):
    files: list[File]


class Search(Strict):
    kind: str | None = None
    search: str | None = None


class Nothing(Strict):
    pass


def start(root: Path, request: Start) -> dict:
    """Begin a new blueprint, or an update of the copy that the service put in ``source``."""
    source = root / SOURCE
    updating = source.is_dir()
    constraints = {"id": request.id, "name": request.name, "tagline": request.tagline}
    state = agent.Session(
        brief=request.brief.strip(),
        source=str(source) if updating else None,
        output=str(source if updating else root / OUTPUT),
        constraints={key: value for key, value in constraints.items() if value is not None},
        options=request.options,
        # An empty explicit workspace selects the catalog that Synapsy ships with.
        workspace=str(root / "catalog"),
        strict=request.strict,
        max_attempts=request.attempts,
        runtime_import=False,
        submit_command=SUBMIT,
    )
    (root / "catalog").mkdir()
    result = (agent.start_update if updating else agent.start)(state, root / SESSION)
    return _reply(root, result)


def submit(root: Path, request: Submit) -> dict:
    """Check the agent's files as the answer to the current stage."""
    folder = root / SESSION
    stage = agent._load(folder).stage
    if stage in agent.ANSWERS:
        _write_answer(folder, agent.ANSWERS[stage], request.files, stage == "plan")
    elif stage == "edit":
        _write_working_copy(folder / agent.WORKING_COPY, request.files)
    return _reply(root, agent.submit(folder))


def read(root: Path, _: Nothing) -> dict:
    """Everything an agent needs to continue a session on another computer."""
    folder = root / SESSION
    session = agent._load(folder)
    result: dict[str, Any] = {
        "stage": session.stage,
        "brief": session.brief,
        "attempts_left": session.max_attempts - session.attempts,
    }
    if session.stage in ("created", "updated"):
        return {**result, "blueprint_id": _identity(session), "files": []}
    context = folder / f"{session.stage}-context"
    paths = [folder / "TASK.md", *sorted(context.iterdir())]
    if session.source:
        paths += package_files(folder / agent.WORKING_COPY)
    return {
        **result,
        "write": agent._answer(session, folder).name,
        "files": [_file(path, folder) for path in paths],
    }


def verify(root: Path, request: Submit) -> dict:
    """Static checks only: the package's code is never executed."""
    package = root / "package"
    package.mkdir()
    _write(package, request.files)
    (root / "catalog").mkdir()
    return verify_blueprint(package, catalog=load_catalog(root / "catalog")).to_dict()


def catalog(root: Path, request: Search) -> dict:
    if request.kind is not None and request.kind not in KINDS:
        raise SynapsyError("Unknown catalog kind; use one of: " + ", ".join(KINDS))
    (root / "catalog").mkdir()
    found = load_catalog(root / "catalog")
    entries = found.of_kind(request.kind) if request.kind else found.entries
    if request.search:
        kinds = [request.kind] if request.kind else sorted({entry.kind for entry in entries})
        entries = [entry for kind in kinds for entry in found.rank(request.search, kind, limit=10)]
    fields = ("kind", "id", "version", "description")
    items = [{name: getattr(entry, name) for name in fields} for entry in entries]
    return {"items": items, "next_page_token": None}


def skill(root: Path, _: Nothing) -> dict:
    return {
        "version": __version__,
        "files": [
            {"path": name, "text": data.decode("utf-8")} for name, data in skill_files().items()
        ],
    }


OPERATIONS = {
    "session.start": (start, Start),
    "session.submit": (submit, Submit),
    "session.read": (read, Nothing),
    "verify": (verify, Submit),
    "catalog": (catalog, Search),
    "skill": (skill, Nothing),
}


def handle(request: Any) -> dict:
    """Run one request. ``root`` is a private folder of the service, empty for a new session."""
    if not isinstance(request, dict) or request.get("operation") not in OPERATIONS:
        raise SynapsyError("Unknown Synapsy extension operation")
    operation, arguments = OPERATIONS[request["operation"]]
    parsed = arguments.model_validate(request.get("arguments") or {})
    if request.get("root"):
        return operation(Path(request["root"]).resolve(strict=True), parsed)
    with tempfile.TemporaryDirectory(prefix="synapsy-") as directory:
        root = Path(directory).resolve()
        return _without_paths(operation(root, parsed), root)


def _reply(root: Path, result: dict) -> dict:
    """The agent-mode reply with the next files to read, relative to the session folder."""
    folder = root / SESSION
    session = agent._load(folder)
    reply = {
        key: value
        for key, value in result.items()
        if key not in {"session", "read", "write", "then", "blueprint", "runtime", "previous_files"}
    }
    if "read" in result:
        paths = [Path(name) for name in result["read"]]
        if session.stage == "draft" and session.source:
            paths += package_files(folder / agent.WORKING_COPY)
        reply["files"] = [_file(path, folder) for path in paths]
    if "write" in result:
        reply["write"] = Path(result["write"]).relative_to(folder).as_posix()
    if session.stage in ("created", "updated"):
        reply["blueprint_id"] = _identity(session)
        # For the service, which adds this folder to the runtime. It is not sent on.
        reply["package"] = Path(session.output).relative_to(root).as_posix()
        return {**_without_paths(reply, root), "package": reply["package"]}
    return _without_paths(reply, root)


def _identity(session: agent.Session) -> str:
    return read_json(Path(session.output) / "manifest.json")["id"]


def _file(path: Path, root: Path) -> dict:
    data = path.read_bytes()
    item: dict[str, Any] = {"path": path.relative_to(root).as_posix()}
    try:
        item["text"] = data.decode("utf-8")
    except UnicodeDecodeError:
        item["base64"] = base64.b64encode(data).decode("ascii")
    if path.stat().st_mode & 0o111:
        item["executable"] = True
    return item


def _content(file: File) -> bytes:
    if (file.text is None) == (file.base64 is None):
        raise SynapsyError(f"Send either text or base64 for {file.path}")
    if file.text is not None:
        return file.text.encode("utf-8")
    try:
        return base64.b64decode(file.base64, validate=True)
    except ValueError as exc:
        raise SynapsyError(f"Invalid base64 for {file.path}") from exc


def _write(root: Path, files: list[File]) -> None:
    if len({file.path for file in files}) != len(files):
        raise SynapsyError("Send each file once")
    for file in files:
        target = package_path(root, file.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_content(file))
        if file.executable:
            target.chmod(0o755)


def _write_answer(folder: Path, answer: str, files: list[File], with_files: bool) -> None:
    names = {file.path for file in files}
    extra = sorted(name for name in names - {answer} if not with_files or name[:6] != "files/")
    if answer not in names or extra:
        allowed = f"{answer} and files under files/" if with_files else answer
        raise SynapsyError(f"Submit {allowed}" + (f", not {', '.join(extra)}" if extra else ""))
    # Each submission is complete, so a file left out of a correction is gone.
    shutil.rmtree(folder / "files", ignore_errors=True)
    _write(folder, files)


def _write_working_copy(copy: Path, files: list[File]) -> None:
    prefix = agent.WORKING_COPY + "/"
    if not files or any(not file.path.startswith(prefix) for file in files):
        raise SynapsyError(f"Submit every file of the edited copy, under {prefix}")
    sent = [file.model_copy(update={"path": file.path.removeprefix(prefix)}) for file in files]
    # Check every path before the copy changes.
    kept = {package_path(copy, file.path) for file in sent}
    for path in package_files(copy):
        if path not in kept:
            path.unlink()
    _write(copy, sent)


def _without_paths(value: Any, root: Path) -> Any:
    """Name files as the agent sees them, in its own session folder."""
    if isinstance(value, dict):
        return {key: _without_paths(item, root) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_paths(item, root) for item in value]
    if isinstance(value, str) and str(root) in value:
        for folder in (f"{root / SESSION}/", f"{root}/", str(root)):
            value = value.replace(folder, "")
    return value


def main() -> None:
    request: Any = None
    try:
        request = parse_json(sys.stdin.buffer.read().decode("utf-8"))
        reply = {"ok": True, "data": handle(request)}
    except ValidationError as exc:
        details = [
            "/".join(map(str, item["loc"])) + ": " + item["type"]
            for item in exc.errors(include_input=False)
        ]
        reply = {"ok": False, "error": "Invalid request: " + "; ".join(details)}
    except (SynapsyError, OSError, UnicodeDecodeError) as exc:
        reply = {"ok": False, "error": str(exc)}
        root = request.get("root") if isinstance(request, dict) else None
        if isinstance(root, str) and root:
            reply = _without_paths(reply, Path(root).resolve())
    json.dump(reply, sys.stdout, allow_nan=False)


if __name__ == "__main__":
    main()
