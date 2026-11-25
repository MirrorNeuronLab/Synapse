"""Refresh the shipped SDK reference snapshot explicitly; never edits the SDK.

Run with an environment containing Synapsy's dependencies:
  python scripts/sync_contracts.py --workspace /path/to/mirror-neuron-set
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

from synapsy.catalog import discover_agents, discover_blocks, discover_projects  # noqa: E402
from synapsy.io import json_text  # noqa: E402
from synapsy.schemas import authoring_contract, sdk_contracts_root  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    sdk = workspace / "mn-python-sdk"
    target = ROOT / "src/synapsy/data"
    target.mkdir(parents=True, exist_ok=True)
    source = sdk_contracts_root(sdk) / "blueprints/schemas"
    shutil.copytree(source, target / "schemas", dirs_exist_ok=True)
    (target / "authoring.json").write_text(json_text(authoring_contract(sdk)))
    entries = (
        discover_agents(workspace / "mn-agents")
        + discover_projects(workspace / "mn-skills", "skill")
        + discover_projects(sdk, "package")
        + discover_blocks(sdk)
    )
    serialized = []
    for entry in entries:
        record = entry.to_dict()
        record["source"] = "reference:" + str(Path(entry.source).relative_to(workspace))
        serialized.append(record)
    (target / "catalog.json").write_text(json_text({"entries": serialized}))
    files = {
        str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(target.rglob("*.json"))
        if path.name != "provenance.json"
    }
    revisions = {
        name: subprocess.check_output(
            ["git", "-C", str(workspace / name), "rev-parse", "HEAD"], text=True
        ).strip()
        for name in ("mn-python-sdk", "mn-agents", "mn-skills")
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
