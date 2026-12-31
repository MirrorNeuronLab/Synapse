"""Deep, offline package verification with complete, located diagnostics."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .catalog import Catalog, load_catalog
from .checks.blocks import check_blocks, check_outputs
from .checks.dependencies import check_air_gap, check_dependencies
from .checks.dynamics import check_dynamics
from .checks.execution import check_execution
from .checks.graph import check_graph
from .checks.motifs import check_handler_motifs, check_motifs
from .checks.policy import check_policies
from .checks.source import check_document_values, check_source
from .io import SynapsyError, package_files, package_path, parse_json, pointer, read_json
from .models import VerificationReport
from .schemas import SchemaBundle, schema_message


def verify_blueprint(
    folder: str | Path,
    *,
    catalog: Catalog | None = None,
    schemas: SchemaBundle | None = None,
    compile_sdk: bool = False,
    prepare_sdk: bool = False,
    runtime_python: str | None = None,
    timeout: int = 60,
) -> VerificationReport:
    root = Path(folder).expanduser().absolute()
    catalog = catalog if catalog is not None else load_catalog()
    schemas = schemas or SchemaBundle(catalog.sdk_root)
    report = VerificationReport(str(root), schemas.source)
    report.checks = {
        "schemas": "not run",
        "topology": "not run",
        "blocks": "not applicable",
        "dependencies": "not run",
        "source": "not run",
        "sdk_compile": "not requested",
        "sdk_prepare": "not requested",
        "live_runtime": "not run: models, services, devices and domain correctness require live qualification",
    }
    if root.is_symlink() or not root.is_dir():
        report.add(
            "error",
            "layout.directory",
            "layout",
            "Blueprint must be an existing, non-symlink directory",
        )
        return report
    root = root.resolve()
    try:
        files = package_files(root)
    except (SynapsyError, OSError) as exc:
        report.add("error", "layout.inventory", "layout", str(exc))
        return report
    report.files = [path.relative_to(root).as_posix() for path in files]
    report.metrics["files"] = len(files)
    for path in files:
        if path.is_symlink():
            report.add(
                "error",
                "layout.symlink",
                "layout",
                "Package symlinks are not portable or allowed",
                path.relative_to(root).as_posix(),
                fix="Include an ordinary file inside the blueprint",
            )
    documents: dict[str, dict] = {}
    paths: dict[str, str] = {}
    valid_roles = set()
    seen = set()

    def read_role(role: str, relative: str, validate: bool = True) -> None:
        try:
            path = package_path(root, relative)
            if relative in seen:
                raise SynapsyError("Document roles must use distinct files")
            seen.add(relative)
            value = read_json(path)
            documents[role], paths[role] = value, relative
            errors = schemas.errors(value, role) if validate else []
            for error in errors:
                report.add(
                    "error",
                    "schema." + role,
                    "schema",
                    schema_message(error),
                    relative,
                    pointer(error.absolute_path),
                    "Follow the selected SDK's canonical schema",
                )
            if (
                validate
                and role.startswith("mn.")
                and value.get("$schema") != schemas.identifier(role)
            ):
                report.add(
                    "error",
                    "schema.extension_id",
                    "schema",
                    "Extension must declare its canonical schema identifier",
                    relative,
                    "/$schema",
                )
            elif not errors:
                valid_roles.add(role)
        except (SynapsyError, OSError) as exc:
            report.add(
                "error",
                "layout.document",
                "layout",
                str(exc),
                relative if isinstance(relative, str) else "",
                fix="Supply a distinct readable package-relative JSON document",
            )

    read_role("manifest", "manifest.json")
    manifest = documents.get("manifest", {})
    # Continue collecting errors even if manifest identity fields are malformed.
    for role in ("workflow", "execution", "contracts", "config", "dependencies"):
        relative = manifest.get(role)
        if isinstance(relative, str):
            read_role(role, relative, role != "config")
    extensions = manifest.get("extensions", {})
    if isinstance(extensions, dict):
        for role, registration in extensions.items():
            if not isinstance(registration, dict) or not isinstance(registration.get("file"), str):
                continue
            if not schemas.supports(role):
                report.add(
                    "error" if registration.get("required") else "warning",
                    "extension.unsupported",
                    "schema",
                    f"Extension is not supported by the selected schema bundle: {role}",
                    "manifest.json",
                    pointer(("extensions", role)),
                    "Use a supported extension or explicitly mark a descriptive extension optional",
                )
            read_role(role, registration["file"], schemas.supports(role))
            if not isinstance(documents.get(role, {}).get("$schema"), str):
                report.add(
                    "error",
                    "extension.schema",
                    "schema",
                    "Extension document requires a schema identifier",
                    registration["file"],
                    "/$schema",
                )
    for role in ("license", "terms"):
        relative = manifest.get(role)
        if isinstance(relative, str):
            try:
                if not package_path(root, relative).is_file():
                    raise SynapsyError("Referenced legal document does not exist")
            except SynapsyError as exc:
                report.add("error", "layout.legal", "layout", str(exc), "manifest.json", "/" + role)
    if (root / "config/overwrite.json").exists():
        read_role("overrides", "config/overwrite.json", False)
    report.checks["schemas"] = "completed: all readable role documents inspected"
    name, tagline = manifest.get("name"), manifest.get("tagline")
    report.metrics["name_characters"] = len(name) if isinstance(name, str) else None
    report.metrics["tagline_characters"] = len(tagline) if isinstance(tagline, str) else None
    report.metrics["tagline_limit"] = 80
    if isinstance(name, str):
        if not name.strip() or name != name.strip() or any(ord(char) < 32 for char in name):
            report.add(
                "error",
                "identity.name",
                "identity",
                "Name must be meaningful, trimmed, and a single line",
                "manifest.json",
                "/name",
            )
        if len(name) > 60:
            report.add(
                "warning",
                "identity.name_length",
                "identity",
                f"Name contains {len(name)} characters; 60 or fewer is recommended for catalog cards (SDK has no maximum)",
                "manifest.json",
                "/name",
            )
    if tagline is None:
        report.add(
            "warning",
            "identity.tagline_missing",
            "identity",
            "Optional tagline is absent",
            "manifest.json",
            "/tagline",
            "Add a concise purpose statement of 1–80 Unicode characters",
        )
    if (
        isinstance(tagline, str)
        and isinstance(manifest.get("description"), str)
        and len(tagline) >= len(manifest["description"])
    ):
        report.add(
            "warning",
            "identity.tagline_description",
            "identity",
            "Tagline should be shorter than the full description",
            "manifest.json",
            "/tagline",
        )
    for document in ("README.md", "SPEC.md"):
        if document not in report.files:
            report.add(
                "warning",
                "docs.missing",
                "documentation",
                f"Authoring guidance recommends {document}",
                document,
                fix="Describe inputs, outputs, operation, limits, and verification",
            )
    if not any(path.startswith("tests/") and path.endswith(".py") for path in report.files):
        report.add(
            "warning",
            "tests.missing",
            "testing",
            "No Python blueprint tests found",
            "tests/",
            fix="Add offline domain and contract tests; live qualification is separate",
        )
    core_valid = {"workflow", "execution"}.issubset(valid_roles)
    blocks = documents.get("mn.blocks", {}) if "mn.blocks" in valid_roles else {}
    ancestors, workers = {}, None
    if core_valid:
        expansion = check_motifs(
            documents["workflow"],
            documents["execution"],
            blocks,
            catalog,
            report,
            paths["workflow"],
        )
        ancestors = check_graph(
            documents["workflow"],
            documents["execution"],
            blocks,
            report,
            paths["workflow"],
            paths["execution"],
            expansion,
        )
        report.checks["topology"] = (
            "completed, including workflow motif bindings"
            if documents["workflow"].get("motifs")
            else "completed"
        )
        check_dynamics(documents["workflow"], documents["execution"], report, paths["workflow"])
        workers = check_execution(
            root,
            documents["workflow"],
            documents["execution"],
            documents.get("config", {}),
            documents.get("dependencies", {}) if "dependencies" in valid_roles else {},
            catalog,
            schemas,
            report,
            paths["execution"],
        )
    if "dependencies" in valid_roles:
        check_dependencies(
            documents["dependencies"],
            documents.get("execution", {}) if "execution" in valid_roles else {},
            catalog,
            report,
            paths["dependencies"],
            paths.get("execution", ""),
            bundle_root=root,
            renamed=schemas.authoring["renamed"],
        )
        if "mn.airgap" in valid_roles and documents["mn.airgap"].get("enabled") is True:
            check_air_gap(
                documents["dependencies"], schemas.air_gapped, report, paths["dependencies"]
            )
        report.checks["dependencies"] = "completed against selected catalogs"
    if "execution" in valid_roles and (
        "dependencies" in valid_roles or "dependencies" not in manifest
    ):
        check_handler_motifs(
            documents.get("dependencies", {}),
            documents["execution"],
            catalog,
            report,
            paths.get("dependencies", "dependencies.json"),
            paths["execution"],
        )
    elif "dependencies" not in manifest:
        report.checks["dependencies"] = "no dependency document declared"
    if core_valid:
        check_policies(
            root,
            documents["workflow"],
            documents["execution"],
            catalog,
            report,
            paths["workflow"],
        )
    if "contracts" in valid_roles:
        check_outputs(documents["contracts"], report, paths["contracts"])
    if blocks and core_valid and {"contracts", "dependencies"}.issubset(valid_roles):
        check_blocks(
            blocks,
            documents["workflow"],
            documents["execution"],
            documents["contracts"],
            documents["dependencies"],
            catalog,
            ancestors,
            report,
            paths["mn.blocks"],
        )
        report.checks["blocks"] = "completed against selected SDK catalog"
    elif blocks:
        report.add(
            "error",
            "block.prerequisites",
            "blocks",
            "Block validation requires valid workflow, execution, contracts, and dependency documents",
            paths["mn.blocks"],
        )
        report.checks["blocks"] = "blocked by invalid or missing role documents"
    if any(
        instance.get("uses", "").startswith("mn.blocks.structured_assessment@")
        for instance in blocks.get("steps", {}).values()
    ):
        llm = documents.get("mn.llm", {}) if "mn.llm" in valid_roles else {}
        config = documents.get("config", {})
        if not llm.get("default_config") and not isinstance(config.get("llm"), dict):
            report.add(
                "error",
                "model.named_config",
                "configuration",
                "Model-capable blocks require a named mn.llm default_config or explicit runtime llm configuration",
                paths.get("mn.llm", "manifest.json"),
                fix="Declare operator-configurable model settings without credentials",
            )
        elif llm.get("default_config") and llm["default_config"] not in llm.get("configs", {}):
            report.add(
                "error",
                "model.config_reference",
                "configuration",
                "Default model configuration does not exist in mn.llm.configs",
                paths["mn.llm"],
                "/default_config",
            )
    check_document_values(documents, paths, root, report)
    check_source(root, files, documents, paths, report, schemas, catalog, workers)
    report.checks["source"] = "completed: AST, file references, and credential patterns"
    report.metrics["catalog_fingerprint"] = catalog.fingerprint
    report.metrics["schema_fingerprint"] = schemas.fingerprint
    for step, requested in (("compile", compile_sdk), ("prepare", prepare_sdk)):
        if not requested:
            continue
        if report.valid:
            _sdk_step(step, root, report, catalog, runtime_python, timeout)
        else:
            report.checks[_STEPS[step][2]] = "blocked by static errors"
    return report


_FAILURE = """except Exception as exc:
 issues=getattr(exc,"issues",())
 print(json.dumps({"ok":False,"type":type(exc).__name__,"message":str(exc)[:2000],"issues":[{"code":i.code,"path":i.file,"pointer":i.pointer,"message":i.message} for i in issues]}))
 sys.exit(1)
"""
_COMPILE = (
    """import json,sys
try:
 from mn_sdk.blueprints import read_blueprint,resolve_config,compile_blueprint
 package=read_blueprint(sys.argv[1])
 compiled=compile_blueprint(package,resolve_config(package))
 print(json.dumps({"ok":True,"fingerprint":compiled.fingerprint}))
"""
    + _FAILURE
)
# Preparation writes its bundle to a private temporary directory that is discarded.
_PREPARE = (
    """import json,sys,tempfile
from pathlib import Path
try:
 from mn_sdk.blueprints import prepare_blueprint
 with tempfile.TemporaryDirectory(prefix="synapsy-prepare-") as tmp:
  skills=Path(sys.argv[2]) if sys.argv[2] else Path(tmp)/"skills"
  skills.mkdir(exist_ok=True)
  prepared=prepare_blueprint(sys.argv[1],Path(tmp)/"bundle",skills=skills)
  manifest=prepared["manifest"]
  agents=manifest.get("agents",{})
  print(json.dumps({"ok":True,"fingerprint":prepared["fingerprint"],"nodes":len(agents.get("nodes",[])),"edges":len(agents.get("edges",[])),"packages":sorted(p["name"] for p in manifest.get("packages",[]))}))
"""
    + _FAILURE
)
_STEPS = {
    "compile": ("compilation", "SDK compilation", "sdk_compile", "compile"),
    "prepare": ("preparation", "SDK preparation", "sdk_prepare", "prepare"),
}


def _sdk_environment(catalog: Catalog) -> dict[str, str]:
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if catalog.motifs_root and "MN_MOTIFS_ROOT" not in environment:
        # The SDK locates motifs from the blueprint's ancestors; a new package may be elsewhere.
        environment["MN_MOTIFS_ROOT"] = str(catalog.motifs_root)
    return environment


def _sdk_step(
    step: str,
    root: Path,
    report: VerificationReport,
    catalog: Catalog,
    runtime_python: str | None,
    timeout: int,
) -> None:
    import sys

    category, label, check, code = _STEPS[step]
    if step == "compile":
        command = ["-c", _COMPILE, str(root)]
    else:
        skills = str(catalog.skills_root) if catalog.skills_root else ""
        command = ["-c", _PREPARE, str(root), skills]
    try:
        result = subprocess.run(
            [runtime_python or sys.executable, "-I", "-B", *command],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=_sdk_environment(catalog),
        )
        # SDK workers can emit other output. Only the final structured result is read.
        value = parse_json(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
        if result.returncode or not value.get("ok"):
            report.add(
                "error",
                "sdk." + code,
                category,
                f"{label} failed ({value.get('type', 'process error')})"
                + (
                    ": " + _safe_diagnostic(value["message"])
                    if not value.get("issues") and value.get("message")
                    else ""
                )
                + "; provider output and payload locals are not displayed",
                fix="Use --python with the matching SDK, blocks, agents, and skills installed, and MN_SDK_BIN for the native mn-sdk binary when it is not beside that Python",
            )
            for issue in value.get("issues", []):
                report.add(
                    "error",
                    "sdk." + issue["code"],
                    category,
                    _safe_diagnostic(issue.get("message", "SDK rejected this document location")),
                    issue["path"],
                    issue["pointer"],
                )
            report.checks[check] = "failed"
        elif step == "compile":
            report.metrics["compiled_fingerprint"] = value["fingerprint"]
            report.checks[check] = "passed; no runtime submission performed"
        else:
            report.metrics["prepared_fingerprint"] = value["fingerprint"]
            report.metrics["prepared_nodes"] = value["nodes"]
            report.metrics["prepared_edges"] = value["edges"]
            report.metrics["prepared_packages"] = value["packages"]
            report.checks[check] = (
                "passed; bundle prepared in a temporary directory and discarded; "
                "no runtime submission performed"
            )
    except subprocess.TimeoutExpired:
        report.add("error", "sdk.timeout", category, f"{label} exceeded {timeout} seconds")
        report.checks[check] = "timed out"
    except (OSError, SynapsyError, TypeError, KeyError):
        report.add(
            "error",
            "sdk.process",
            category,
            f"Could not obtain an {label} result",
            fix="Check --python and install the matching SDK components",
        )
        report.checks[check] = "failed"


def _safe_diagnostic(message: str) -> str:
    import re

    from .checks.source import SECRET_PATTERN

    message = SECRET_PATTERN.sub("[redacted]", str(message))
    for name, value in os.environ.items():
        if len(value) >= 4 and any(
            word in name.upper() for word in ("KEY", "TOKEN", "PASSWORD", "SECRET")
        ):
            message = message.replace(value, "[redacted]")
    message = re.sub(
        r"(?i)(api[_-]?key|token|password|secret)([\s:=]+)[^\s,;]+", r"\1\2[redacted]", message
    )
    return message[:2000]
