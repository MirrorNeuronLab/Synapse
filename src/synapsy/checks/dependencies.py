from __future__ import annotations

import re
from collections.abc import Collection
from hashlib import sha256
from pathlib import Path
from typing import Any

from packaging.specifiers import InvalidSpecifier, Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from ..catalog import SDK_PACKAGE, Catalog, agent_identity
from ..io import SynapsyError, package_path, pointer, walk_json
from ..models import VerificationReport
from .access import LOAD_GRANT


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


EXACT_RELEASE = re.compile(r"(?:==)?\s*[0-9][A-Za-z0-9.!+-]*")


def _check_public_skill(
    record: dict[str, Any], catalog: Catalog, report: VerificationReport, path: str, location: str
) -> None:
    entry = catalog.find("public_skill", record["name"])
    reviewed = entry.metadata["dependency"] if entry else {}
    if reviewed.get("repo") != record["repo"]:
        report.add(
            "warning",
            "dependency.public_skill",
            "dependencies",
            f"Public skill {record['name']} from {record['repo']} is not on the SDK whitelist",
            path,
            location,
            "Review its instructions and scripts, or select a whitelisted public skill",
        )
    elif reviewed["ref"] != record["ref"]:
        report.add(
            "warning",
            "dependency.public_skill_ref",
            "dependencies",
            f"Public skill {record['name']} is not at the commit the SDK whitelist reviewed",
            path,
            location + "/ref",
            f"Pin ref to {reviewed['ref']}",
        )


def _check_dynamic_skills(
    dependencies: dict[str, Any],
    execution: dict[str, Any],
    catalog: Catalog,
    report: VerificationReport,
    path: str,
) -> None:
    """Skills a step may load while it runs. The operator's catalog has the final say."""
    policy = dependencies.get("dynamic_skills", {})
    if policy.get("enabled") is not True:
        return
    for index, name in enumerate(policy["allow"]):
        if catalog.find("public_skill", name) is None:
            report.add(
                "warning",
                "dependency.dynamic_skill",
                "dependencies",
                f"Dynamic skill {name} is not on the SDK whitelist",
                path,
                f"/dynamic_skills/allow/{index}",
                "Allow a whitelisted public skill, or review this one before approving it",
            )
    if not any(
        isinstance(value, dict) and LOAD_GRANT in (value.get("wasm_capabilities") or [])
        for _, value in walk_json(execution)
    ):
        report.add(
            "warning",
            "dependency.dynamic_skills_unused",
            "dependencies",
            f"No Wasm step has the {LOAD_GRANT} grant, so no step can load a dynamic skill",
            path,
            "/dynamic_skills",
            "Declare the skills under skills instead; container steps cannot load more",
        )


def check_air_gap(
    dependencies: dict[str, Any],
    published: dict[str, bool],
    report: VerificationReport,
    path: str,
) -> None:
    """An air-gapped blueprint uses only skills that work offline once installed."""
    for field in ("skills", "packages"):
        for index, record in enumerate(dependencies.get(field, [])):
            # packages lists the SDK's own components, and skills imported as WIT.
            if field == "packages" and record.get("source") != "skill":
                continue
            kind, source, name = record.get("type", "pip"), record.get("source"), record["name"]
            known = None
            if kind == "microservice" or (kind == "wit" and source == "skill"):
                known = published.get(name)
            elif kind == "pip" and source != "payload":
                folder = re.sub("[-.]", "_", name.lower()).removeprefix("mirrorneuron_")
                known = published.get(folder)
            value = record.get("air-gapped")
            if known is not None:
                # A declaration cannot turn a published false into true.
                value = known and value is not False
            if value is True:
                continue
            # A public skill may carry the value in its SKILL.md, read at preparation.
            undecided = value is None and kind == "agent_skill"
            report.add(
                "warning" if undecided else "error",
                "dependency.air_gapped",
                "dependencies",
                f"{name} needs the internet, so an air-gapped blueprint cannot use it"
                if value is False
                else f"{name} does not say whether it works without the internet",
                path,
                f"/{field}/{index}",
                "Remove it"
                if value is False
                else 'If it works offline once installed, add "air-gapped": true to its record',
            )


def _check_sdk_packages(
    packages: list[dict[str, Any]], catalog: Catalog, report: VerificationReport, path: str
) -> None:
    unified = [item for item in packages if item.get("name") == SDK_PACKAGE]
    if not unified:
        return
    earlier = []
    for item in packages:
        entry = catalog.find("package", str(item.get("name", "")))
        if entry and entry.metadata.get("superseded_by"):
            earlier.append(entry.id)
    if earlier:
        report.add(
            "error",
            "dependency.sdk_combined",
            "dependencies",
            f"{SDK_PACKAGE} replaces {', '.join(earlier)}; one blueprint cannot declare both",
            path,
            "/packages",
            f"Select components with {SDK_PACKAGE} extras",
        )
    entry = catalog.find("package", SDK_PACKAGE)
    known = set(entry.metadata.get("extras", [])) if entry else set()
    for item in unified:
        for extra in sorted(set(item.get("extras", [])) - known):
            report.add(
                "error",
                "dependency.sdk_extra",
                "dependencies",
                f"{SDK_PACKAGE} has no extra named {extra}",
                path,
                "/packages",
                "Use: " + ", ".join(sorted(known)),
            )


def check_dependencies(
    dependencies: dict[str, Any],
    execution: dict[str, Any],
    catalog: Catalog,
    report: VerificationReport,
    path: str,
    execution_path: str,
    *,
    bundle_root: Path | None = None,
    renamed: Collection[str] = (),
) -> None:
    seen = set()
    if dependencies.get("agents"):
        report.add(
            "error",
            "agent.declared",
            "dependencies",
            "Agent templates are not packages; reference them from execution.json by their mn-motifs uses reference",
            path,
            "/agents",
        )
    for field, kind in (("packages", "package"), ("skills", "skill")):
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
                if record["type"] == "agent_skill":
                    _check_public_skill(record, catalog, report, path, f"/{field}/{index}")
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
            if record.get("exports") and not EXACT_RELEASE.fullmatch(version):
                report.add(
                    "error",
                    "dependency.exports_version",
                    "dependencies",
                    f"{name} exports functions, so it needs one exact version",
                    path,
                    location + "/version",
                )
            if entry is None and record.get("source") == "payload":
                target = f"payloads/{record.get('path', '')}".rstrip("/")
                if not any(f == target or f.startswith(target + "/") for f in report.files):
                    report.add(
                        "error",
                        "dependency.payload",
                        "dependencies",
                        f"{name} should ship in {target}, which does not exist",
                        path,
                        location + "/path",
                    )
            elif entry is None:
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
    _check_sdk_packages(dependencies.get("packages", []), catalog, report, path)
    _check_dynamic_skills(dependencies, execution, catalog, report, path)
    for location, value in walk_json(execution):
        if not isinstance(value, dict) or not isinstance(value.get("uses"), str):
            continue
        identifier, _, api_version = value["uses"].partition("@")
        identifier = agent_identity(identifier)
        if not identifier.startswith("mn-motifs.") or identifier in renamed:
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
        elif api_version and str(entry.metadata.get("version")) != api_version:
            report.add(
                "error",
                "agent.api_version",
                "dependencies",
                "Agent API version does not match the catalog",
                execution_path,
                pointer((*location, "uses")),
            )
    report.metrics["declared_dependencies"] = len(seen)
