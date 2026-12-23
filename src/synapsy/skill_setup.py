"""Install the packaged agent skill where Claude Code, Codex and similar agents read it."""

from __future__ import annotations

import hashlib
import shutil
from importlib.resources import files
from pathlib import Path

from . import __version__
from .io import SynapsyError, json_text, read_json

SKILL = "synapsy"
MARKER = ".synapsy-skill.json"
# Personal skill folders, relative to the home folder.
AGENTS = {"claude": ".claude/skills", "codex": ".agents/skills"}


def skill_files() -> dict[str, bytes]:
    root = Path(str(files("synapsy").joinpath("skills", SKILL)))
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _digest(contents: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name, data in sorted(contents.items()):
        digest.update(f"{name}\0{len(data)}\0".encode() + data)
    return digest.hexdigest()


def _installed(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != MARKER
    }


def skill_status(folder: Path) -> str:
    """missing, current, outdated, or a folder Synapsy must not change."""
    if folder.is_symlink():
        return "linked"
    if not folder.exists():
        return "missing"
    marker = folder / MARKER
    if not folder.is_dir() or not marker.is_file():
        return "not from synapsy"
    installed = _digest(_installed(folder))
    if installed != read_json(marker).get("sha256"):
        return "edited"
    return "current" if installed == _digest(skill_files()) else "outdated"


def setup(agents: list[str], *, home: Path | None = None, check: bool = False) -> dict:
    """Report each agent's skill, installing or updating only Synapsy's own unedited copy."""
    unknown = sorted(set(agents) - set(AGENTS))
    if unknown:
        raise SynapsyError(f"Unknown agent: {', '.join(unknown)}; use {' or '.join(AGENTS)}")
    contents = skill_files()
    results = {}
    for agent in agents:
        folder = (home or Path.home()) / AGENTS[agent] / SKILL
        status = skill_status(folder)
        if not check and status in {"missing", "outdated"}:
            if status == "outdated":
                for name in [*_installed(folder), MARKER]:
                    (folder / name).unlink()
            for name, data in contents.items():
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            (folder / MARKER).write_text(
                json_text({"version": __version__, "sha256": _digest(contents)}), encoding="utf-8"
            )
            status = "installed" if status == "missing" else "updated"
        results[agent] = {"path": str(folder), "status": status}
    ready = {"current", "installed", "updated"}
    return {
        "version": __version__,
        "command": shutil.which("synapsy"),
        "agents": results,
        "ready": all(item["status"] in ready for item in results.values()),
    }
