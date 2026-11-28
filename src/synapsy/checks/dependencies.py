from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from ..catalog import Catalog
from ..io import SynapsyError, package_path, pointer, walk_json
from ..models import VerificationReport


def version_constraint(value: str) -> SpecifierSet:
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "\r\n;@"):
        raise SynapsyError("Dependency version must be a nonempty release or PEP 440 constraint")
    text = value.strip()
    try:
        return SpecifierSet(f"=={Version(text)}")
    except InvalidVersion:
        pass
    try:
        clauses = []
        for clause in text.split(","):
            match = re.fullmatch(
                r"(==|!=)?\s*v?([0-9]+(?:\.[0-9]+)*)\.[xX*](?:\.[xX*])*", clause.strip()
            )
            clauses.append(
                str(Specifier(f"{match[1] or '=='}{match[2]}.*" if match else clause.strip()))
            )
        return SpecifierSet(",".join(clauses))
    except InvalidSpecifier as exc:
        raise SynapsyError(
            "Use an exact release, PEP 440 range, or trailing x/* wildcard; URLs, markers, ^ and bare * are invalid"
        ) from exc


def check_dependencies(
    dependencies: dict[str, Any],
    execution: dict[str, Any],
    catalog: Catalog,
    report: VerificationReport,
    path: str,
    execution_path: str,
    *,
    bundle_root: Path | None = None,
) -> None:
    seen = set()
    declared = set()
    for field, kind in (("packages", "package"), ("skills", "skill"), ("agents", "agent")):
        for index, record in enumerate(dependencies.get(field, [])):
            if (
                record.get("type") == "wit"
                and record.get("source") == "payload"
                and bundle_root is not None
            ):
                try:
                    component = package_path(bundle_root, "payloads/" + record["path"])
                    with component.open("rb") as stream:
                        digest = sha256()
                        header = stream.read(8)
                        digest.update(header)
                        for chunk in iter(lambda: stream.read(65536), b""):
                            digest.update(chunk)
                    if header != b"\0asm\x0d\0\x01\0" or digest.hexdigest() != record["sha256"]:
                        raise SynapsyError("The bundled WIT component differs from its declaration")
                except (OSError, SynapsyError) as exc:
                    report.add(
                        "error",
                        "dependency.wit",
                        "dependencies",
                        str(exc),
                        path,
                        f"/{field}/{index}",
                    )
            if record.get("type") in {"npm", "agent_skill", "wit", "microservice"}:
                # External sources are pinned by runtime preparation. The
                # offline Python distribution catalog cannot resolve them.
                key = (
                    "wit" if record["type"] == "microservice" else record["type"],
                    record["name"],
                )
                if key in seen:
                    report.add(
                        "error",
                        "dependency.duplicate",
                        "dependencies",
                        f"Duplicate {record['type']} dependency: {record['name']}",
                        path,
                        f"/{field}/{index}",
                    )
                seen.add(key)
                if record["type"] != "microservice":
                    continue
                models = execution.get("runtime", {}).get("models", {})
                model = models.get(record["service"]) if isinstance(models, dict) else None
                spec = model.get("model_spec") if isinstance(model, dict) else None
                docker = spec.get("docker") if isinstance(spec, dict) else None
                if not (
                    isinstance(docker, dict)
                    and spec.get("source") == "docker"
                    and model.get("provider") == spec.get("provider") == "docker_model_runner"
                    and model.get("model")
                    and model["model"] == spec.get("id")
                    and model.get("backend")
                    and model["backend"] == spec.get("backend")
                    and spec.get("protocol") in {"http_json", "openai"}
                    and re.fullmatch(
                        r"[a-z0-9][a-z0-9./:_-]*@sha256:[0-9a-f]{64}",
                        str(docker.get("image", "")),
                    )
                ):
                    report.add(
                        "error",
                        "dependency.microservice",
                        "dependencies",
                        f"Skill {record['name']} requires a digest-pinned Docker service in runtime.models.{record['service']}",
                        path,
                        f"/{field}/{index}/service",
                    )
                if "client_version" not in record:
                    continue
                name = "mirrorneuron-" + record["name"].replace("_", "-")
                version = record["client_version"]
            else:
                name, version = record["name"], record["version"]
            location = f"/{field}/{index}"
            normalized = canonicalize_name(name)
            declared.add(normalized)
            if normalized in seen:
                report.add(
                    "error",
                    "dependency.duplicate",
                    "dependencies",
                    f"Dependency is declared more than once: {name}",
                    path,
                    location,
                )
            seen.add(normalized)
            try:
                constraint = version_constraint(version)
            except SynapsyError as exc:
                report.add(
                    "error",
                    "dependency.version",
                    "dependencies",
                    str(exc),
                    path,
                    location + "/version",
                )
                continue
            entry = catalog.find(kind, name)
            if entry is None:
                report.add(
                    "error",
                    "dependency.unknown",
                    "dependencies",
                    f"No {kind} catalog entry for {name}",
                    path,
                    location,
                    "Configure the owning catalog path; verify the distribution name",
                )
            elif not entry.version:
                report.add(
                    "warning",
                    "dependency.unresolved_version",
                    "dependencies",
                    f"Catalog release cannot be resolved for {name}",
                    path,
                    location,
                    "Use a tagged checkout or a catalog with explicit versions",
                )
            else:
                try:
                    matches = constraint.contains(entry.version, prereleases=True)
                except InvalidVersion:
                    matches = False
                if not matches:
                    report.add(
                        "error",
                        "dependency.version_mismatch",
                        "dependencies",
                        f"Catalog version {entry.version} does not satisfy the declared constraint for {name}",
                        path,
                        location + "/version",
                        "Update the declaration or select the matching catalog version",
                    )
            if any(char in version for char in "><~,*xX"):
                report.add(
                    "info",
                    "dependency.range",
                    "dependencies",
                    f"{name} uses a release range; exact pins improve reproducibility",
                    path,
                    location + "/version",
                )
    for location, value in walk_json(execution):
        if not isinstance(value, dict) or not isinstance(value.get("uses"), str):
            continue
        identifier, _, api_version = value["uses"].partition("@")
        if not identifier.startswith("mn-agents."):
            continue
        entry = catalog.find("agent", identifier)
        if entry is None:
            report.add(
                "error",
                "agent.unknown",
                "dependencies",
                f"Unknown reusable agent: {identifier}",
                execution_path,
                pointer((*location, "uses")),
            )
        else:
            if api_version and str(entry.metadata.get("version")) != api_version:
                report.add(
                    "error",
                    "agent.api_version",
                    "dependencies",
                    "Agent API version does not match the catalog",
                    execution_path,
                    pointer((*location, "uses")),
                )
            if canonicalize_name(entry.distribution) not in declared:
                report.add(
                    "error",
                    "agent.undeclared",
                    "dependencies",
                    f"Agent distribution must be declared: {entry.distribution}",
                    path,
                    "/agents",
                )
    report.metrics["declared_dependencies"] = len(seen)
