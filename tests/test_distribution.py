"""Packaged reference integrity checks; these do not require a sibling SDK."""

import hashlib
import json
from importlib.resources import files


def test_reference_snapshot_hashes_match():
    data = files("synapsy").joinpath("data")
    provenance = json.loads(data.joinpath("provenance.json").read_text())
    for relative, expected in provenance["files"].items():
        assert hashlib.sha256(data.joinpath(relative).read_bytes()).hexdigest() == expected


def test_no_machine_paths_in_reference_snapshot():
    catalog = json.loads(files("synapsy").joinpath("data/catalog.json").read_text())
    assert all(entry["source"].startswith("reference:") for entry in catalog["entries"])
