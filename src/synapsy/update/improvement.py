"""Improve a policy from the results of earlier runs.

The evidence is an ``improvement-request`` of ``run_experience_skill``, which a person approved
for sharing. Such an update may change the policy and nothing around it, so that the code, the
operations and the workflow that were tested before stay the same.
"""

from __future__ import annotations

from pathlib import Path

from ..checks.policy import POLICY_FILE, loosened, policy_file
from ..io import SynapsyError, package_files, read_json
from ..models import UpdateDraft, VerificationReport
from .package import Changes

MAX_EVIDENCE = 1_000_000
NEXT_STEP = (
    "Rehearse the old and the new version with rehearsal_trials_skill. "
    "A person then accepts the new one"
)


def load_evidence(path: Path) -> dict:
    """Read an improvement request."""
    if path.is_file() and path.stat().st_size > MAX_EVIDENCE:
        raise SynapsyError(f"The evidence is larger than {MAX_EVIDENCE} bytes")
    value = read_json(path)
    if not isinstance(value.get("summary"), list) or not isinstance(value.get("failures"), list):
        raise SynapsyError(
            "The evidence is not an improvement-request of run_experience_skill: "
            "it needs the lists summary and failures"
        )
    if not value["summary"] and not value["failures"]:
        raise SynapsyError("The evidence is empty; there is nothing to learn from")
    return value


def improvable_policies(root: Path) -> dict:
    """The policies of a blueprint with their operations, by name."""
    names = [
        match[1]
        for path in package_files(root)
        if (match := POLICY_FILE.fullmatch(path.relative_to(root).as_posix()))
    ]
    if not names:
        raise SynapsyError("This blueprint has no policy to improve")
    return {
        name: {part: read_json(root / policy_file(name, part)) for part in ("policy", "operations")}
        for name in sorted(names)
    }


def check_improvement_files(draft: UpdateDraft) -> list[str]:
    return [
        f"/files/{index}: evidence can only change {policy_file('<name>')} and the version in "
        "manifest.json"
        for index, item in enumerate(draft.files)
        if item.action != "change"
        or not (POLICY_FILE.fullmatch(item.path) or item.path == "manifest.json")
    ]


def check_improvement(original: Path, edited: Path, changes: Changes) -> list[str]:
    """Problems of an edited copy that changed more than its policies."""
    problems, improved = [], []
    for name in [*changes.added, *changes.changed, *changes.removed]:
        if name == "manifest.json" and name in changes.changed:
            before, after = read_json(original / name), read_json(edited / name)
            if {**before, "version": None} != {**after, "version": None}:
                problems.append("manifest.json: evidence can change only its version")
        elif name in changes.changed and POLICY_FILE.fullmatch(name):
            improved.append(name)
        else:
            problems.append(f"{name}: restore it; evidence can change only a policy")
    if not improved:
        problems.append("No policy changed")
    for name in improved:
        before, after = read_json(original / name), read_json(edited / name)
        problems += [
            f"{name}: keep {key}" for key in ("id", "inputs") if before.get(key) != after.get(key)
        ]
        if before.get("version") == after.get("version"):
            problems.append(f"{name}: raise its version")
    return problems


def report_loosened(
    original: Path, edited: Path, changes: Changes, report: VerificationReport
) -> None:
    """Tell a person what each changed policy now allows that it did not allow before."""
    for name in changes.changed:
        if not (match := POLICY_FILE.fullmatch(name)):
            continue
        before, after = read_json(original / name), read_json(edited / name)
        try:
            found = loosened(before, after, read_json(edited / policy_file(match[1], "operations")))
        except (AttributeError, KeyError, TypeError):
            found = ["the earlier version was not valid, so they cannot be compared"]
        for item in found:
            report.add("info", "policy.loosened", "policies", item, name)
        report.metrics.setdefault("loosened", {})[match[1]] = found
