"""Refresh the shipped SDK reference snapshot explicitly; never edits the SDK.

Run with an environment containing Synapsy's dependencies:
  python scripts/sync_contracts.py --workspace /path/to/mirror-neuron-set
Pass --keep-sdk to refresh only the mn-motifs and mn-skills entries and keep
the bundled SDK schemas, authoring contract, package, block and public skill entries.
Versions come from the release list in mn-deploy, and each skill's documentation and
requirements from its published wheel, because the source may be ahead of the release.
This needs network access; MN_PIP_INDEX_URL selects another index. A skill that was
never published is skipped.
Reference blueprints come from --blueprints (default: <workspace>/mn-blueprints);
without either, the bundled reference blueprints are kept. Each is recorded with
its manifest and bounded role documents so standalone composition can use it.
Review the resulting data/provenance.json and contract changes before release.
"""

from __future__ import annotations

import argparse
import email
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from configparser import ConfigParser
from pathlib import Path

from packaging.utils import canonicalize_name, parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
# The rules for policies, which `synapsy verify` runs.
COMPONENT = "policy_step.wasm"
PACKAGE_INDEX = (
    "https://us-central1-python.pkg.dev/mirrorneuron-public-packages/agent-skills/simple/"
)
sys.path.insert(0, str(ROOT / "src"))

from synapsy.catalog import (  # noqa: E402
    RELEASE_LIST,
    SDK_KINDS,
    SDK_PROJECT,
    discover_blueprints,
    discover_motifs,
    discover_projects,
    discover_sdk,
    released_versions,
    sdk_project,
)
from synapsy.checks.execution import renamed  # noqa: E402
from synapsy.create import load_reference_context  # noqa: E402
from synapsy.io import json_text, read_json  # noqa: E402
from synapsy.schemas import authoring_contract, sdk_contracts_root  # noqa: E402


def git_revision(path: Path) -> str:
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()


def download(entries: list, folder: Path) -> dict[str, Path]:
    """The wheel of each entry's exact release; pip fails if one was not published."""
    index = os.environ.get("MN_PIP_INDEX_URL", PACKAGE_INDEX)
    subprocess.run(
        [sys.executable, "-m", "pip", "download", "--quiet", "--no-deps"]
        + ["--only-binary=:all:", "--index-url", index, "--dest", str(folder)]
        + [f"{entry.distribution}=={entry.version}" for entry in entries],
        check=True,
    )
    return {parse_wheel_filename(path.name)[0]: path for path in folder.glob("*.whl")}


def describe_release(entry, wheel: Path) -> None:
    """Replace what the source says about a skill with what its release contains."""
    with zipfile.ZipFile(wheel) as archive:
        info = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        package = email.message_from_bytes(archive.read(info))
        points = info.replace("METADATA", "entry_points.txt")
        parser = ConfigParser(delimiters=("=",), interpolation=None)
        parser.optionxform = str
        if points in archive.namelist():
            parser.read_string(archive.read(points).decode())
    parser.remove_section("console_scripts")
    text = package.get_payload(decode=True).decode()
    entry.metadata["documentation"] = text.strip()[:12000] + "\n"
    entry.metadata["dependencies"] = package.get_all("Requires-Dist", [])
    entry.metadata["requires_python"] = package.get("Requires-Python", "")
    entry.metadata["entry_points"] = {name: dict(parser[name]) for name in parser.sections()}


def released_skills(root: Path) -> list:
    entries = discover_projects(root, "skill")
    for entry in entries:
        if "unpublished" in entry.metadata:
            print(f"Skipped {entry.id}: it was never published")
    entries = [entry for entry in entries if "unpublished" not in entry.metadata]
    packages = [entry for entry in entries if entry.distribution]
    with tempfile.TemporaryDirectory() as folder:
        wheels = download(packages, Path(folder))
        for entry in packages:
            describe_release(entry, wheels[canonicalize_name(entry.distribution)])
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--keep-sdk", action="store_true")
    parser.add_argument("--blueprints", type=Path, help="mn-blueprints checkout to bundle")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    sdk = sdk_project(workspace / SDK_PROJECT)
    target = ROOT / "src/synapsy/data"
    target.mkdir(parents=True, exist_ok=True)
    if released_versions(workspace / "mn-skills") is None:
        parser.error(f"The release list is missing: {workspace / RELEASE_LIST}")
    entries = discover_motifs(workspace / "mn-motifs") + released_skills(workspace / "mn-skills")
    if args.keep_sdk:
        bundled = read_json(target / "catalog.json")["entries"]
        sdk_records = [item for item in bundled if item["kind"] in SDK_KINDS]
        sdk_revision = read_json(target / "provenance.json")["sources"][SDK_PROJECT]
    else:
        source = sdk_contracts_root(sdk) / "blueprints/schemas"
        # Only schema documents are reference data; Synapsy owns its package modules.
        shutil.copytree(
            source,
            target / "schemas",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("*.py", "__pycache__"),
        )
        (target / "authoring.json").write_text(json_text(authoring_contract(sdk)))
        entries += discover_sdk(sdk)
        sdk_records = []
        sdk_revision = git_revision(sdk)
    serialized = []
    for entry in entries:
        record = entry.to_dict()
        record["source"] = "reference:" + str(Path(entry.source).relative_to(workspace))
        serialized.append(record)
    serialized += sdk_records
    blueprints = args.blueprints or workspace / "mn-blueprints"
    if blueprints.is_dir():
        blueprints = blueprints.resolve()
        names = read_json(target / "authoring.json")["renamed"]
        for entry in discover_blueprints(blueprints):
            execution = read_json(Path(entry.source) / entry.metadata["execution"])
            if next(renamed(execution, names), None):
                # The current SDK rejects it, so it must not guide new blueprints.
                print(f"Skipped {entry.id}: it uses renamed runners or templates")
                continue
            record = entry.to_dict()
            location = Path(entry.source).relative_to(blueprints).as_posix()
            record["source"] = "reference:mn-blueprints/" + location
            record["metadata"] = {
                **record["metadata"],
                "role_documents": load_reference_context(Path(entry.source)),
            }
            serialized.append(record)
        blueprint_revision = git_revision(blueprints)
    elif args.blueprints:
        parser.error(f"--blueprints is not a directory: {args.blueprints}")
    else:
        bundled = read_json(target / "catalog.json")["entries"]
        serialized += [item for item in bundled if item["kind"] == "blueprint"]
        blueprint_revision = read_json(target / "provenance.json")["sources"].get(
            "mn-blueprints", "none"
        )
    (target / "catalog.json").write_text(json_text({"entries": serialized}))
    shutil.copyfile(workspace / "mn-motifs/components" / COMPONENT, target / COMPONENT)
    files = {
        str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted([*target.rglob("*.json"), target / COMPONENT])
        if path.name != "provenance.json"
    }
    revisions = {
        "mn-motifs": "sha256:"
        + hashlib.sha256((workspace / "mn-motifs/index.json").read_bytes()).hexdigest(),
        SDK_PROJECT: sdk_revision,
        "mn-skills": git_revision(workspace / "mn-skills"),
        "mn-blueprints": blueprint_revision,
    }
    (target / "provenance.json").write_text(
        json_text(
            {
                "format": "MirrorNeuron blueprint v1",
                "sources": revisions,
                "files": files,
                "license": "MIT; source schema and catalog copyrights remain with MirrorNeuron contributors",
                "note": "A versioned authoring reference, not proof of installed runtime capabilities. Configured sources replace their bundled catalogs.",
            }
        )
    )


if __name__ == "__main__":
    main()
