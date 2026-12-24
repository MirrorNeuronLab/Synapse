"""Apply a verified copy to the blueprint, file by file, or write it as a new folder."""

from __future__ import annotations

import os
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from .. import __version__
from ..catalog import Catalog
from ..io import SynapsyError, fingerprint, json_text, read_json
from ..models import UpdateDraft, VerificationReport
from ..schemas import SchemaBundle
from .package import Changes, compare, snapshot


def publish_update(
    edited: Path,
    source: Path,
    base: dict[str, str],
    changes: Changes,
    report: VerificationReport,
    *,
    request: str,
    catalog: Catalog,
    schemas: SchemaBundle,
    draft: UpdateDraft | None = None,
    output: Path | None = None,
) -> VerificationReport:
    """Write the reviewed files. In place, only changed files are touched.

    Git data, environments and other excluded folders in the blueprint are never read or
    written. The replaced files are kept in ``.synapsy/previous``.
    """
    if compare(base, snapshot(edited)) != changes:
        raise SynapsyError("The working copy changed after it was checked; submit it again")
    record = {
        "request": request,
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "version": __version__,
        "files": changes.to_dict(),
        "draft_hash": fingerprint(draft.model_dump()) if draft else None,
        "catalog_hash": catalog.fingerprint,
        "schema_hash": schemas.fingerprint,
    }
    report.blueprint = str(output or source)
    if output is not None:
        _write_copy(edited, output, record, draft, report, source)
    else:
        _write_in_place(edited, source, base, changes, record, draft, report)
    return report


def _metadata(
    folder: Path, record: dict, draft: UpdateDraft | None, report: VerificationReport, origin: Path
) -> None:
    provenance = origin / "provenance.json"
    history = read_json(provenance) if provenance.is_file() else {"generator": "synapsy"}
    history["updates"] = [*history.get("updates", []), record]
    folder.mkdir(exist_ok=True)
    (folder / "provenance.json").write_text(json_text(history), encoding="utf-8")
    # These files are committed with the blueprint, so they name no folder on this computer.
    result = {**report.to_dict(), "blueprint": Path(report.blueprint).name}
    del result["schema_source"]
    (folder / "verification.json").write_text(json_text(result), encoding="utf-8")
    if draft:
        (folder / "update.json").write_text(json_text(draft.model_dump()), encoding="utf-8")
    else:
        (folder / "update.json").unlink(missing_ok=True)


def _write_copy(
    edited: Path,
    output: Path,
    record: dict,
    draft: UpdateDraft | None,
    report: VerificationReport,
    source: Path,
) -> None:
    check_output(output, source)
    with tempfile.TemporaryDirectory(prefix=".synapsy-update-", dir=output.parent) as temporary:
        staging = Path(temporary) / "blueprint"
        staging.mkdir()
        for name in snapshot(edited):
            (staging / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(edited / name, staging / name)
        _metadata(staging / ".synapsy", record, draft, report, source / ".synapsy")
        # Reserve the name, then rename over our own empty folder.
        try:
            output.mkdir()
        except FileExistsError as exc:
            raise SynapsyError("Output appeared meanwhile; nothing was overwritten") from exc
        try:
            staging.replace(output)
        except OSError:
            output.rmdir()
            raise


def check_output(output: Path, source: Path) -> None:
    if output.exists() or output.is_symlink():
        raise SynapsyError("Output already exists; choose a new path")
    if not output.parent.is_dir():
        raise SynapsyError("Output parent directory must exist")
    if output.resolve().is_relative_to(source.resolve()):
        raise SynapsyError("Choose an output outside the blueprint")


def _replace(origin: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".synapsy-", dir=target.parent)
    os.close(descriptor)
    try:
        shutil.copy2(origin, temporary)
        os.replace(temporary, target)
    except OSError:
        Path(temporary).unlink(missing_ok=True)
        raise


def _write_in_place(
    edited: Path,
    source: Path,
    base: dict[str, str],
    changes: Changes,
    record: dict,
    draft: UpdateDraft | None,
    report: VerificationReport,
) -> None:
    moved = compare(base, snapshot(source))
    if moved:
        names = [*moved.added, *moved.changed, *moved.removed]
        raise SynapsyError(
            "The blueprint changed after this update started, so nothing was written. "
            "Start a new update. Changed: " + ", ".join(names[:10])
        )
    metadata = source / ".synapsy"
    if metadata.is_symlink() or (metadata / "previous").is_symlink():
        raise SynapsyError("The blueprint's .synapsy folder must not be a link")
    previous = metadata / "previous"
    if previous.exists():
        shutil.rmtree(previous)
    previous.mkdir(parents=True)
    # Kept on this computer to compare or restore; not part of the blueprint's history.
    (previous / ".gitignore").write_text("*\n", encoding="utf-8")
    replaced = previous / "files"
    for name in [*changes.changed, *changes.removed]:
        (replaced / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, replaced / name)
    try:
        for name in [*changes.added, *changes.changed]:
            _replace(edited / name, source / name)
        for name in changes.removed:
            (source / name).unlink()
        _metadata(metadata, record, draft, report, metadata)
    except BaseException:
        for name in [*changes.changed, *changes.removed]:
            _replace(replaced / name, source / name)
        for name in changes.added:
            (source / name).unlink(missing_ok=True)
        _drop_empty(source, changes.added)
        raise
    _drop_empty(source, changes.removed)


def _drop_empty(root: Path, names: list[str]) -> None:
    """Remove folders that lost their last file, and no others."""
    for name in names:
        folder = (root / name).parent
        while folder != root and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
