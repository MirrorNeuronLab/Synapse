"""Regenerate the golden replay cases from the test helpers and the bundled catalog.

Run from the repository root after an intended change to plans, helpers or the
bundled catalog, then record snapshots:

  rm -rf tests/golden/*/
  python tests/golden/regenerate.py
  SYNAPSY_UPDATE_GOLDEN=1 python -m pytest tests/test_golden.py

Review the reply and snapshot diffs before committing.
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from synapsy.catalog import load_catalog
from synapsy.create import offline_plan
from tests.conftest import draft_for
from tests.test_dynamics import dynamic_draft, dynamic_plan
from tests.test_motifs import motif_plan

root = Path("tests/golden")
# An empty explicit workspace selects the bundled reference catalog.
catalog = load_catalog(Path(tempfile.mkdtemp()))


def case(name, brief, replies, **options):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "case.json").write_text(json.dumps({"brief": brief, **options}, indent=2) + "\n")
    for index, (stage, text) in enumerate(replies, 1):
        (folder / f"{index:02d}-{stage}.txt").write_text(text)


def pretty(model):
    return json.dumps(model.model_dump(), indent=2, ensure_ascii=False)


brief = "Assess supplied incident evidence and publish structured findings"
plan = offline_plan(brief, catalog, identifier="incident_assessment", name="Incident Assessment")
draft = draft_for(plan, catalog)
case(
    "blocks_assessment",
    brief,
    [
        ("draft", "```json\n" + pretty(draft) + "\n```\n"),
        ("plan", "Here is the complete plan.\n\n" + pretty(plan) + "\n"),
    ],
)

case(
    "dynamic_search",
    "Match questions to notes and search the archive only for the ones left open",
    [
        ("draft", pretty(dynamic_draft(catalog))),
        ("plan", "```json\n" + pretty(dynamic_plan(catalog)) + "\n```"),
    ],
    options={"dynamic": True, "auto_fix": True},
)

motif = motif_plan(catalog)
motif_draft = draft_for(motif, catalog)
case(
    "motif_fan_out",
    "Plan a review, run two specialists in parallel and reconcile their results",
    [("draft", pretty(motif_draft)), ("plan", "```\n" + pretty(motif) + "\n```")],
)

broken_draft = motif_draft.model_dump()
broken_draft["selections"][0]["version"] = "7"
untested = motif.model_copy(deep=True)
untested.files.pop("tests/test_review.py")
case(
    "repair_strict",
    "Plan a review, run two specialists in parallel and reconcile their results",
    [
        ("draft", json.dumps(broken_draft, indent=2)),
        ("draft", pretty(motif_draft)),
        ("plan", pretty(untested)),
        ("plan", pretty(motif)),
    ],
    strict=True,
)
