"""Bounded, strict, portable file handling shared by all authoring boundaries."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

MAX_DOCUMENT = 4 * 1024 * 1024
MAX_FILES = 10_000
EXCLUDED = {
    ".git",
    ".venv",
    ".cache",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "build",
    "dist",
    ".synapsy",
}


class SynapsyError(ValueError):
    """An actionable error safe to display without a traceback or private locals."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise SynapsyError("Duplicate JSON property")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise SynapsyError("Non-finite JSON numbers are not allowed")


def parse_json(text: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except json.JSONDecodeError as exc:
        raise SynapsyError(f"Malformed JSON at line {exc.lineno}, column {exc.colno}") from exc
    except RecursionError as exc:
        raise SynapsyError("JSON nesting exceeds the supported depth") from exc


FENCED_JSON = re.compile(r"```(?:json)?[ \t]*\n(.*?)\n[ \t]*```", re.DOTALL)


def json_document(text: str) -> str:
    """The single JSON document in a model reply: bare, in one fenced block, or after prose.

    Only the extracted span is returned; parse_json still applies its strict rules.
    """
    text = text.strip()
    if len(text.encode()) > MAX_DOCUMENT:
        raise SynapsyError("Composition document exceeds 4 MiB")
    if text.startswith("{"):
        return text
    blocks = FENCED_JSON.findall(text)
    if len(blocks) > 1:
        raise SynapsyError(
            "The reply contains several fenced blocks; return exactly one JSON object"
        )
    if blocks:
        return blocks[0].strip()
    start = text.find("{")
    if start > 0:
        try:
            _, end = json.JSONDecoder().raw_decode(text, start)
        except (json.JSONDecodeError, RecursionError):
            return text
        return text[start:end]
    return text


def read_text(path: Path, limit: int = MAX_DOCUMENT) -> str:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise SynapsyError(f"File exceeds {limit} bytes: {path.name}")
        return data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise SynapsyError(f"Cannot read UTF-8 file: {path.name}") from exc


def read_json(path: Path, *, object_only: bool = True) -> Any:
    value = parse_json(read_text(path))
    if object_only and not isinstance(value, dict):
        raise SynapsyError(f"Expected a JSON object: {path.name}")
    return value


def json_text(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n"


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json_text(value).encode()).hexdigest()


def relative_path(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
        or PurePosixPath(value).is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise SynapsyError("Expected a package-relative POSIX path without traversal")
    return value


def package_path(root: Path, value: str) -> Path:
    relative_path(value)
    candidate = root
    for part in value.split("/"):
        candidate = candidate / part
        if candidate.is_symlink():
            raise SynapsyError("Package symlinks are not allowed")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise SynapsyError("Path escapes the package")
    return candidate


def package_files(root: Path) -> list[Path]:
    result = []
    for parent, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if name not in EXCLUDED)
        for name in dirs[:]:
            path = Path(parent) / name
            if path.is_symlink():
                result.append(path)
                dirs.remove(name)
        result.extend(Path(parent) / name for name in sorted(files))
        if len(result) > MAX_FILES:
            raise SynapsyError(f"Package exceeds {MAX_FILES} files")
    return sorted(result)


def pointer(parts: Any) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def walk_json(value: Any, location: tuple = ()):
    yield location, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from walk_json(child, (*location, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_json(child, (*location, index))
