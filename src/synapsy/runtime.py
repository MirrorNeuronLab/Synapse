"""Hand a finished blueprint to an installed MirrorNeuron runtime through its `mn` command.

The blueprint is already written when this runs, so nothing here raises: a failed import is
reported with its reason and the command that tries it again.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import zipfile
from contextlib import suppress
from pathlib import Path

from .io import SynapsyError, package_files

DEADLINE_SECONDS = 180


def find_mn() -> str | None:
    """The `mn` on PATH, or the one in the runtime's own folder."""
    home = Path(os.environ.get("MN_HOME") or "~/.mn").expanduser()
    return shutil.which("mn") or shutil.which("mn", path=str(home / "bin"))


def add_to_runtime(blueprint: Path, *, wanted: bool = True) -> dict:
    """Import a blueprint folder into the runtime's custom catalog, when there is a runtime."""
    if not wanted:
        return {"status": "skipped"}
    command = find_mn()
    if command is None:
        return {"status": "no_runtime"}
    try:
        added = _import(command, blueprint)
    except (SynapsyError, OSError, ValueError) as exc:
        return {
            "status": "failed",
            "reason": str(exc),
            "retry": shlex.join(["mn", "blueprint", "import", str(blueprint)]),
        }
    known = {key: added[key] for key in ("blueprint_id", "origin", "replaced") if key in added}
    return {"status": "added", **known}


def describe(result: dict) -> tuple[str, bool] | None:
    """One line for a person and whether it is good news; None when there is nothing to say."""
    if result["status"] == "failed":
        reason = result["reason"].rstrip(".")
        return f"Not added to the runtime: {reason}. Try again: {result['retry']}", False
    if result["status"] != "added":
        return None
    identity = result.get("blueprint_id", "the blueprint")
    if result.get("origin") == "catalog":
        return f"The runtime's catalog already has this blueprint: {identity}", True
    verb = "Replaced in" if result.get("replaced") else "Added to"
    return f"{verb} the runtime's custom blueprints: {identity}", True


def _import(command: str, blueprint: Path) -> dict:
    # A ZIP also reaches a runtime on another machine, which cannot read this folder.
    with tempfile.TemporaryDirectory(prefix="synapsy-import-") as directory:
        archive = Path(directory) / "blueprint.zip"
        with zipfile.ZipFile(
            archive, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False
        ) as package:
            for file in package_files(blueprint):
                if file.is_symlink():
                    raise SynapsyError("Package symlinks are not allowed")
                package.write(file, file.relative_to(blueprint).as_posix())
        code, output, errors = _run([command, "blueprint", "import", str(archive), "--json"])
    try:
        reply = json.loads(output)
    except ValueError:
        reply = None
    reply = reply if isinstance(reply, dict) else {}
    if code == 0 and isinstance(reply.get("data"), dict):
        return reply["data"]
    error = reply.get("error")
    if isinstance(error, dict) and error.get("message"):
        reason = " ".join(str(error[key]) for key in ("message", "hint") if error.get(key))
    else:
        lines = [line.strip() for line in errors.splitlines() if line.strip()]
        reason = lines[0] if lines else f"mn blueprint import exited with code {code}"
    raise SynapsyError(reason[:500])


def _run(command: list[str]) -> tuple[int, str, str]:
    """Run `mn` in its own process group, so a deadline or Ctrl+C also ends its helpers."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        output, errors = process.communicate(timeout=DEADLINE_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise SynapsyError(f"mn did not answer within {DEADLINE_SECONDS} seconds") from exc
    finally:
        if process.poll() is None:
            _stop(process)
    return process.returncode, output, errors


def _stop(process: subprocess.Popen) -> None:
    def send(name: str) -> None:
        with suppress(ProcessLookupError, PermissionError):
            if hasattr(os, "killpg"):
                os.killpg(process.pid, getattr(signal, name))
            else:
                process.kill()

    send("SIGTERM")
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        send("SIGKILL")
        process.communicate()
