# Golden replay cases

Each folder is one recorded composition: `case.json` (brief and options) and the
model replies in order, named by stage (`01-draft.txt`, `02-plan.txt`, ...).
`tests/test_golden.py` replays them through both composition stages, creates and
strictly verifies the package, and compares the result with `expected.json`.

The replies are synthetic, written in shapes models return: fenced, wrapped in
prose, or needing a repair (`repair_strict` has a wrong catalog version, then a plan
missing tests under `--strict`). They are not captured from a live provider.

They use the bundled reference catalog, so a contracts sync that changes versions
requires regenerating them; see `regenerate.py`.
