"""Validate staged blueprints and publish their files atomically."""

from __future__ import annotations

import tempfile
from pathlib import Path

from .. import __version__
from ..catalog import Catalog
from ..io import (
    SynapsyError,
    fingerprint,
    json_text,
)
from ..models import BlueprintPlan, CompositionDraft, VerificationReport
from ..schemas import SchemaBundle
from ..verify import verify_blueprint
from .assembly import assemble


class CreationError(SynapsyError):
    def __init__(self, message: str, report: VerificationReport | None = None):
        super().__init__(message)
        self.report = report


def validate_plan(
    plan: BlueprintPlan, catalog: Catalog, schemas: SchemaBundle, *, scratch: Path | None = None
) -> VerificationReport:
    with tempfile.TemporaryDirectory(prefix=".synapsy-check-", dir=scratch) as directory:
        root = Path(directory)
        assemble(plan, root)
        report = verify_blueprint(root, catalog=catalog, schemas=schemas)
        report.blueprint = plan.id
        return report


def create_blueprint(
    plan: BlueprintPlan,
    output: Path,
    *,
    catalog: Catalog,
    schemas: SchemaBundle | None = None,
    strict: bool = False,
    compile_sdk: bool = False,
    prepare_sdk: bool = False,
    runtime_python: str | None = None,
    draft: CompositionDraft | None = None,
) -> VerificationReport:
    output = output.expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise SynapsyError(
            "Output already exists; choose a new folder (existing blueprints are never overwritten)"
        )
    if not output.parent.is_dir():
        raise SynapsyError("Output parent directory must exist")
    schemas = schemas or SchemaBundle(catalog.sdk_root)
    with tempfile.TemporaryDirectory(prefix=".synapsy-create-", dir=output.parent) as temporary:
        staging = Path(temporary) / "blueprint"
        staging.mkdir()
        assemble(plan, staging)
        report = verify_blueprint(
            staging,
            catalog=catalog,
            schemas=schemas,
            compile_sdk=compile_sdk,
            prepare_sdk=prepare_sdk,
            runtime_python=runtime_python,
        )
        report.blueprint = str(output)
        if not report.passes(strict):
            raise CreationError(
                "Generated blueprint failed verification; output was not created", report
            )
        metadata = staging / ".synapsy"
        metadata.mkdir()
        (metadata / "plan.json").write_text(json_text(plan.model_dump()), encoding="utf-8")
        if draft is not None:
            # The reviewed problem reading, selections with reasons, and topology.
            (metadata / "draft.json").write_text(json_text(draft.model_dump()), encoding="utf-8")
        (metadata / "verification.json").write_text(json_text(report.to_dict()), encoding="utf-8")
        (metadata / "provenance.json").write_text(
            json_text(
                {
                    "generator": "synapsy",
                    "version": __version__,
                    "plan_hash": fingerprint(plan.model_dump()),
                    "draft_hash": fingerprint(draft.model_dump()) if draft else None,
                    "catalog_hash": catalog.fingerprint,
                    "schema_source": schemas.source,
                    "schema_hash": schemas.fingerprint,
                    "references": plan.references,
                }
            ),
            encoding="utf-8",
        )
        # Reserve the name before publication, then rename over our own empty dir.
        # This rejects concurrent creators without ever replacing existing data.
        try:
            output.mkdir()
        except FileExistsError as exc:
            raise SynapsyError(
                "Output appeared during generation; nothing was overwritten"
            ) from exc
        try:
            staging.replace(output)
        except OSError:
            output.rmdir()
            raise
    return report
