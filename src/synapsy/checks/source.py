from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from packaging.utils import canonicalize_name

from ..catalog import SDK_PACKAGE, Catalog
from ..io import SynapsyError, package_path, parse_json, pointer, read_text, walk_json
from ..models import VerificationReport
from ..schemas import SchemaBundle
from ..wiring import companion_modules, declared_components, declares_sdk
from .execution import Workers

SECRET_KEY = re.compile(
    r"^(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|password|private[_-]?key|authorization)$",
    re.I,
)
ENV_VALUE = re.compile(
    r"^(?:\$\{[A-Z_][A-Z0-9_]*\}|\{env:[A-Z_][A-Z0-9_]*\}|env:[A-Z_][A-Z0-9_]*)$"
)
SECRET_PATTERN = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}|AKIA[A-Z0-9]{16})\b"
)


def is_literal_secret(key: str, value: Any) -> bool:
    return bool(
        SECRET_KEY.fullmatch(key)
        and isinstance(value, str)
        and value
        and not ENV_VALUE.fullmatch(value)
        and value.lower()
        not in {"changeme", "change_me", "placeholder", "your_api_key", "your-api-key"}
    )


def check_document_values(
    documents: dict[str, dict], paths: dict[str, str], root: Path, report: VerificationReport
) -> None:
    for role, document in documents.items():
        path = paths[role]
        for location, value in walk_json(document):
            if (
                location
                and isinstance(location[-1], str)
                and is_literal_secret(location[-1], value)
            ):
                report.add(
                    "error",
                    "security.secret",
                    "security",
                    "Literal credential detected (value redacted)",
                    path,
                    pointer(location),
                    "Use a named environment variable or runtime secret injection",
                )
            if location and location[-1] in {"$file", "$json_file", "$json_string_file"}:
                report.add(
                    "error",
                    "format.include",
                    "layout",
                    "Arbitrary document includes are not canonical",
                    path,
                    pointer(location),
                    "Use fixed role documents and ordinary package-relative references",
                )
            # Interfaces name files a run will write; those cannot exist in the package.
            run_artifact = role == "config" and location[:1] == ("interfaces",)
            if isinstance(value, str) and value.startswith("@/") and not run_artifact:
                try:
                    target = package_path(root, value[2:])
                    if not target.exists():
                        raise SynapsyError("Referenced package asset does not exist")
                    if (
                        location
                        and location[-1] == "prompt_file"
                        and (not target.is_file() or target.stat().st_size > 262144)
                    ):
                        raise SynapsyError(
                            "Prompt file must be a UTF-8 file no larger than 256 KiB"
                        )
                except (SynapsyError, OSError) as exc:
                    report.add("error", "source.asset", "source", str(exc), path, pointer(location))


def module_path(root: Path, reference: str) -> tuple[Path | None, str]:
    module, _, function = reference.partition(":")
    if (
        not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module)
        or function
        and not re.fullmatch(r"[A-Za-z_]\w*", function)
    ):
        return None, function
    relative = module.replace(".", "/")
    for prefix in ("payloads/", ""):
        for suffix in (".py", "/__init__.py"):
            candidate = package_path(root, prefix + relative + suffix)
            if candidate.is_file():
                return candidate, function
    return None, function


def check_source(
    root: Path,
    files: list[Path],
    documents: dict[str, dict],
    paths: dict[str, str],
    report: VerificationReport,
    schemas: SchemaBundle,
    catalog: Catalog,
    workers: Workers | None = None,
) -> None:
    def check_uploaded(module: Path, location: tuple, role: str) -> None:
        # A handler or hook is imported in the worker, which has only uploaded folders.
        parts = module.relative_to(root).parts
        if workers is None or parts[0] != "payloads" or {".", parts[1]} & workers.uploaded:
            return
        report.add(
            "error",
            "source.not_uploaded",
            "source",
            f"No worker receives payloads/{parts[1]}, which holds this module",
            paths[role],
            pointer(location),
            f'Add upload_paths: [{{"source": "{parts[1]}", "target": "{parts[1]}"}}] to execution.defaults.worker.with',
        )

    trees: dict[Path, ast.AST] = {}
    risky = []
    lines = 0
    docs_text = ""
    declared = set()
    for kind in ("packages", "skills", "agents"):
        records = documents.get("dependencies", {}).get(kind, [])
        if isinstance(records, list):
            declared.update(
                canonicalize_name(item["name"])
                for item in records
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            )
            # A microservice with a client version installs its Python client too.
            declared.update(
                canonicalize_name("mirrorneuron-" + item["name"])
                for item in records
                if isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and "client_version" in item
            )
    packages = documents.get("dependencies", {}).get("packages", [])
    packages = [item for item in packages if isinstance(item, dict)] if packages else []
    if declares_sdk(packages) or declared_components(packages, catalog):
        declared.add(SDK_PACKAGE)  # Every SDK distribution ships the same modules.
    companions = companion_modules(packages, catalog)
    owners = {}
    for entry in catalog.entries:
        for module in entry.metadata.get("modules", []):
            owners[module] = entry
        agent_module = entry.metadata.get("python", {}).get("module")
        if agent_module:
            owners[agent_module] = entry
    for path in files:
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            continue
        if path.name in {"README.md", "SPEC.md", "SAFETY.md"}:
            try:
                docs_text += read_text(path).lower()
            except SynapsyError:
                pass
        if path.name == ".env" or path.suffix in {".pem", ".key", ".p12"}:
            report.add(
                "error",
                "security.sensitive_file",
                "security",
                "Credential-bearing file must not be distributed",
                relative,
                fix="Move secrets outside the blueprint",
            )
        if path.suffix not in {
            ".py",
            ".json",
            ".md",
            ".toml",
            ".yaml",
            ".yml",
            ".sh",
            ".txt",
            ".env",
        } and path.name not in {".env", ".env.example"}:
            continue
        try:
            text = read_text(path)
        except SynapsyError:
            report.add(
                "warning",
                "source.uninspected",
                "source",
                "Text file is unreadable or exceeds the 4 MiB inspection limit",
                relative,
            )
            continue
        if SECRET_PATTERN.search(text):
            report.add(
                "error",
                "security.secret_pattern",
                "security",
                "Credential or private-key pattern found (value redacted)",
                relative,
            )
        if path.suffix == ".json" and relative not in paths.values():
            try:
                extra = parse_json(text)
                for location, value in walk_json(extra):
                    if (
                        location
                        and isinstance(location[-1], str)
                        and is_literal_secret(location[-1], value)
                    ):
                        report.add(
                            "error",
                            "security.secret",
                            "security",
                            "Literal credential detected (value redacted)",
                            relative,
                            pointer(location),
                        )
            except SynapsyError as exc:
                report.add("error", "source.json", "source", str(exc), relative)
        if path.suffix != ".py":
            continue
        lines += len(text.splitlines())
        try:
            tree = ast.parse(text, filename=relative)
            compile(tree, relative, "exec")  # Syntax/compile check only; never executes.
        except (SyntaxError, ValueError, RecursionError) as exc:
            report.add(
                "error",
                "source.syntax",
                "source",
                "Python source does not compile",
                relative,
                line=getattr(exc, "lineno", None),
                fix="Fix the syntax before SDK compilation",
            )
            continue
        trees[path] = tree
        imports = []
        for node in ast.walk(tree):
            if (
                relative.startswith("payloads/")
                and documents.get("manifest", {}).get("payload_api") == "mn.blueprint.v1"
            ):
                _check_api_import(node, schemas, companions, report, relative)
            if isinstance(node, ast.Import):
                imports.extend((item.name, node.lineno) for item in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append((node.module, node.lineno))
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    for target in targets:
                        if isinstance(target, ast.Name) and is_literal_secret(
                            target.id, node.value.value
                        ):
                            report.add(
                                "error",
                                "security.source_secret",
                                "security",
                                "Literal credential assignment (value redacted)",
                                relative,
                                line=node.lineno,
                            )
            elif isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name in {"eval", "exec", "os.system", "os.popen"} or name.startswith(
                    "subprocess."
                ):
                    risky.append(relative)
                    report.add(
                        "warning",
                        "security.execution",
                        "security",
                        "Dynamic code or shell execution needs worker isolation and review",
                        relative,
                        line=node.lineno,
                        fix="Use the runtime's declared sandbox and bounded execution contracts",
                    )
                if name.startswith("subprocess.") and any(
                    keyword.arg == "shell"
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is True
                    for keyword in node.keywords
                ):
                    report.add(
                        "warning",
                        "security.shell",
                        "security",
                        "shell=True requires careful input handling",
                        relative,
                        line=node.lineno,
                    )
            elif isinstance(node, ast.Raise) and isinstance(node.exc, (ast.Call, ast.Name)):
                name = ast.unparse(node.exc.func if isinstance(node.exc, ast.Call) else node.exc)
                if name == "NotImplementedError":
                    report.add(
                        "error",
                        "source.stub",
                        "source",
                        "Unimplemented payload code",
                        relative,
                        line=node.lineno,
                    )
        for module, line in imports:
            owner = owners.get(module.split(".")[0])
            if (
                relative.startswith("payloads/")
                and owner
                and canonicalize_name(owner.distribution or owner.id) not in declared
            ):
                report.add(
                    "error",
                    "source.undeclared_dependency",
                    "dependencies",
                    f"Payload imports {module} without declaring {owner.distribution or owner.id}",
                    relative,
                    line=line,
                    fix="Declare the owning distribution and version in dependencies.json",
                )
            if relative.startswith("payloads/") and (
                module.startswith("mn_sdk._") or module.startswith("mn_sdk.blueprints.")
            ):
                report.add(
                    "warning",
                    "source.internal_sdk",
                    "source",
                    "Payload imports an SDK implementation module",
                    relative,
                    line=line,
                    fix="Prefer documented blueprint authoring and integration APIs",
                )
            if module.split(".")[0] in {"subprocess", "docker", "opencode"}:
                risky.append(relative)
    if risky and not any(
        word in docs_text for word in ("sandbox", "openshell", "container isolation")
    ):
        report.add(
            "error",
            "security.sandbox_note",
            "security",
            "Code/shell-driving payloads require an explicit sandbox boundary",
            "SPEC.md",
            fix="Document the runtime isolation, permissions, and limits",
        )
    for role, document in documents.items():
        for location, value in walk_json(document):
            if (
                role in {"workflow", "execution"}
                and location
                and location[-1] in {"definition", "handler"}
                and isinstance(value, str)
            ):
                try:
                    local, function = module_path(root, value)
                except SynapsyError:
                    local, function = None, ""
                if location[-1] == "handler" and ":" in value and workers:
                    # The SDK's own step command resolves a module, never module:function.
                    if not workers.custom_command:
                        report.add(
                            "error",
                            "source.handler_reference",
                            "source",
                            f"Handler {value} must be a module name whose module defines run()",
                            paths[role],
                            pointer(location),
                            f"Use {value.partition(':')[0]} and define run(context, **options) in it",
                        )
                if local is not None and location[-1] == "handler":
                    check_uploaded(local, location, role)
                owner = owners.get(value.split(".")[0])
                if local is None and owner is None:
                    report.add(
                        "error",
                        "source.missing_module",
                        "source",
                        f"Executable module does not exist in the package or catalog: {value}",
                        paths[role],
                        pointer(location),
                    )
                elif (
                    owner
                    and owner.id != SDK_PACKAGE  # Every worker image already has the SDK.
                    and canonicalize_name(owner.distribution or owner.id) not in declared
                ):
                    report.add(
                        "error",
                        "source.undeclared_dependency",
                        "dependencies",
                        f"Executable module requires {owner.distribution or owner.id}",
                        paths[role],
                        pointer(location),
                    )
                elif local in trees:
                    symbols = {
                        node.name
                        for node in trees[local].body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    }
                    if location[-1] == "handler" and "run" not in symbols:
                        report.add(
                            "error",
                            "source.handler_entrypoint",
                            "source",
                            "Handler modules must define run()",
                            local.relative_to(root).as_posix(),
                        )
            if not isinstance(value, str) or not value.startswith("domain.") or ":" not in value:
                continue
            try:
                target, function = module_path(root, value)
            except SynapsyError:
                target, function = None, ""
            if target is not None:
                check_uploaded(target, location, role)
            if target is None:
                report.add(
                    "error",
                    "source.missing_hook",
                    "source",
                    f"Domain module does not exist: {value}",
                    paths[role],
                    pointer(location),
                    "Place the implementation under payloads/domain/",
                )
            elif target in trees and function not in {
                node.name
                for node in trees[target].body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }:
                report.add(
                    "error",
                    "source.missing_function",
                    "source",
                    f"Domain function is not defined: {function}",
                    target.relative_to(root).as_posix(),
                    fix="Define the referenced top-level function",
                )
    report.metrics.update(python_files=len(trees), python_lines=lines)
    report.checks["payload_execution"] = (
        "not run: static inspection never imports or executes blueprint code"
    )


def _allowed_import(module: str, name: str | None, exports: dict, companions: set[str]) -> bool:
    """The SDK's payload rule: blueprint exports and public names of declared components."""

    def within(parent: str) -> bool:
        return module == parent or module.startswith(parent + ".")

    if within("mn_sdk.blocks") or within("mn_blueprint_blocks"):
        return False
    if any(within(companion) for companion in companions):
        hidden = any(part.startswith("_") for part in module.split("."))
        return not hidden and (name is None or not name.startswith(("_", "*")))
    if within("mn_sdk"):
        if module == "mn_sdk.blueprint":
            return name in exports
        return name in exports.get(module.removeprefix("mn_sdk.blueprint."), [])
    return module.split(".")[0] not in {"mn_cli", "mn_api", "mn_context_engine_sdk"}


def _check_api_import(
    node: ast.AST,
    schemas: SchemaBundle,
    companions: set[str],
    report: VerificationReport,
    path: str,
) -> None:
    imports = []
    if isinstance(node, ast.Import):
        imports = [(alias.name, None) for alias in node.names]
    elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
        imports = [(node.module, alias.name) for alias in node.names]
    exports = schemas.authoring["exports"]
    for module, name in imports:
        if not _allowed_import(module, name, exports, companions):
            report.add(
                "error",
                "source.payload_api",
                "source",
                f"Import of {module} is outside the declared mn.blueprint.v1 authoring API",
                path,
                line=node.lineno,
                fix="Use mn_sdk.blueprint exports, or select the component with an mn-sdk extra",
            )
