"""Refresh the shipped SDK reference snapshot explicitly; never edits the SDK.

Run with an environment containing Synapsy's dependencies:
  python scripts/sync_contracts.py --workspace /path/to/mirror-neuron-set
Pass --keep-sdk to refresh only the mn-motifs and mn-skills entries and keep
the bundled SDK schemas, authoring contract, package, block and public skill entries.
Reference blueprints come from --blueprints (default: <workspace>/mn-blueprints);
without either, the bundled reference blueprints are kept. Each is recorded with
its manifest and bounded role documents so standalone composition can use it.
Review the resulting data/provenance.json and contract changes before release.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from synapsy.catalog import (  # noqa: E402
    SDK_KINDS,
    SDK_PROJECT,
    discover_blueprints,
    discover_motifs,
    discover_projects,
    discover_sdk,
    sdk_project,
)
from synapsy.checks.execution import renamed  # noqa: E402
from synapsy.create import load_reference_context  # noqa: E402
from synapsy.io import json_text, read_json  # noqa: E402
from synapsy.schemas import authoring_contract, sdk_contracts_root  # noqa: E402


def git_revision(path: Path) -> str:
    return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()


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
    entries = discover_motifs(workspace / "mn-motifs") + discover_projects(
        workspace / "mn-skills", "skill"
    )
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
    files = {
        str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(target.rglob("*.json"))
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
