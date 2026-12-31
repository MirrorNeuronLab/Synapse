"""Handler steps that follow a policy: writing, checking and improving one."""

import copy
import json
from importlib.resources import files
from pathlib import Path

import pytest

from synapsy import agent
from synapsy.catalog import Catalog, Entry
from synapsy.checks.policy import MOTIF, loosened, policy_file, policy_report
from synapsy.create import (
    assemble,
    check_draft,
    check_fill,
    draft_request,
    plan_request,
    validate_plan,
)
from synapsy.create.policies import EXAMPLE
from synapsy.io import SynapsyError
from synapsy.models import BlueprintPlan, CompositionDraft, UpdateDraft
from synapsy.schemas import SchemaBundle
from synapsy.update import compare, copy_package, current_topology, review_edits, snapshot
from synapsy.update.composition import change_request, update_draft_request
from synapsy.update.improvement import load_evidence

from .conftest import draft_for
from .test_dynamics import dynamic_plan, errors

COMPONENT = Path(str(files("synapsy").joinpath("data/policy_step.wasm")))
DIGEST = json.loads(files("synapsy").joinpath("data/provenance.json").read_text())["files"][
    "policy_step.wasm"
]
HANDLER = '''"""Record one note by following its policy."""

from mn_sdk.blueprint.motifs import load_policy, run_policy_step
from mn_sdk.blueprint.steps import receive_input, repair_hint, send_output

from domain import journal


def run(context, policy, **options):
    note = receive_input(context, required_keys=("note",)).payload["note"]
    calls = {
        "notes.read": journal.read,
        "journal.find": journal.find,
        "journal.add": journal.add,
    }
    result = run_policy_step(
        *load_policy(policy),
        {"note": note},
        calls,
        key=context.idempotency_key,
        revision=str(repair_hint(context)),
    )
    data = {"result": {"outcome": result["outcome"], "reason": result["reason"]}}
    return send_output({"report": {"document": {"title": "Note", "sections": []}, "data": data}})
'''
JOURNAL = '''"""A journal in memory, for the example."""

ENTRIES = {}


def read(arguments):
    return {"text": arguments["note"], "length": len(arguments["note"])}


def find(arguments):
    return {"count": sum(entry["text"] == arguments["note"] for entry in ENTRIES.values())}


def add(arguments):
    ENTRIES[arguments["key"]] = arguments["entry"]
    return {}
'''
EVIDENCE = {
    "summary": [{"approach": "quick", "runs": 30, "completed": 12}],
    "failures": [{"approach": "quick", "outcome": "needs_person", "cause": "slow_journal"}],
    "successes": [],
    "left_out": {"unseen": 4, "failures": 0, "successes": 0},
}


@pytest.fixture
def offered(catalog):
    """The bundled catalog as it will be once the motif is published."""
    metadata = {"motif_kind": "handler", "uses": f"{MOTIF}@1", "sha256": DIGEST}
    entry = Entry("motif", MOTIF, "Follow a policy", str(COMPONENT), "1", "", metadata)
    return Catalog([*catalog.entries, entry], catalog.sdk_root)


@pytest.fixture(autouse=True)
def next_sdk(monkeypatch):
    """The SDK that has the policy functions, until the bundled snapshot has them."""
    original = SchemaBundle.__init__

    def load(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.authoring = copy.deepcopy(self.authoring)
        names = self.authoring["exports"]["motifs"]
        names += {"CallRefused", "load_policy", "run_policy_step"} - set(names)

    monkeypatch.setattr(SchemaBundle, "__init__", load)


def policy_plan(catalog) -> BlueprintPlan:
    data = dynamic_plan(catalog).model_dump()
    data.update(id="note_journal", name="Note Journal", tagline="Record a note once")
    control = {"retry": {"max_attempts": 2, "backoff_seconds": 1}, "timeout_seconds": 600}
    run = {"handler": "domain.record", "with": {"policy": "record_note"}}
    data["workflow"] = {
        "steps": [
            {"id": "record", "run": run, "control": control},
            {"id": "publish", "needs": ["record"]},
        ]
    }
    data["execution"]["workers"] = {"by_step": {"record": {"with": {"motifs": [f"{MOTIF}@1"]}}}}
    data["execution"]["defaults"]["worker"]["with"]["image"] = (
        "localhost/mirror-neuron/note_journal:1.0.0"
    )
    data["config"] = {"inputs": {"payload": {"note": ""}}}
    data["dependencies"]["motifs"] = [{"uses": f"{MOTIF}@1", "sha256": DIGEST}]
    publish = data["extensions"]["mn.blocks"]["document"]["steps"]["publish"]
    publish["inputs"]["report"]["step_id"] = "record"
    data["files"] = {
        "payloads/docker_worker/Dockerfile": data["files"]["payloads/docker_worker/Dockerfile"],
        "payloads/domain/record.py": HANDLER,
        "payloads/domain/journal.py": JOURNAL,
        policy_file("record_note"): json.dumps(EXAMPLE["policy"], indent=2),
        policy_file("record_note", "operations"): json.dumps(EXAMPLE["operations"], indent=2),
        "tests/test_journal.py": "def test_contract():\n    assert True\n",
    }
    return BlueprintPlan.model_validate(data)


def policy_draft(catalog) -> CompositionDraft:
    data = draft_for(policy_plan(catalog), catalog).model_dump()
    data["topology"]["steps"][0]["policy"] = {"name": "record_note", "reason": "Confirm the entry"}
    data["selections"].append(
        {"kind": "motif", "id": MOTIF, "version": "1", "reason": "Follows the policy"}
    )
    return CompositionDraft.model_validate(data)


def edited_policy(update, base=EXAMPLE["policy"]):
    policy = copy.deepcopy(base)
    update(policy)
    return policy


def test_the_example_in_the_instructions_is_valid(catalog):
    report = policy_report(EXAMPLE["policy"], EXAMPLE["operations"], catalog)
    assert report["valid"], report["problems"]


def test_a_plan_with_a_policy_preserves_its_draft_and_verifies(tmp_path, offered, schemas):
    plan, draft = policy_plan(offered), policy_draft(offered)
    assert check_draft(draft, offered) == []
    assert check_fill(plan, draft, offered) == []
    report = validate_plan(plan, offered, schemas, scratch=tmp_path)
    assert report.passes(strict=True), report.to_dict()["findings"]
    assert len(report.metrics["policies"]["record_note"]) == 64
    assert current_topology(plan).steps[0].policy.name == "record_note"


def test_a_blueprint_without_a_policy_is_not_checked_for_one(tmp_path, catalog, schemas, plan):
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert "policies" not in report.checks and "policies" not in report.metrics


def test_policies_are_offered_only_with_their_component(catalog, offered, schemas):
    assert MOTIF not in draft_request("Record notes", catalog).instructions
    assert MOTIF in draft_request("Record notes", offered).instructions
    fixed = plan_request(draft_for(policy_plan(offered), offered), offered, schemas).instructions
    follows = plan_request(policy_draft(offered), offered, schemas).instructions
    assert "run_policy_step" not in fixed and "run_policy_step" in follows


@pytest.mark.parametrize(
    "update, problem",
    [
        (lambda d: d["selections"].pop(), f"/topology/steps/0/policy: select the motif {MOTIF}"),
        (
            lambda d: d["topology"]["steps"][1].update(policy=d["topology"]["steps"][0]["policy"]),
            "/topology/steps/1/policy: only a handler step can follow a policy",
        ),
    ],
)
def test_a_draft_needs_the_motif_and_a_handler(offered, update, problem):
    data = policy_draft(offered).model_dump()
    update(data)
    assert problem in check_draft(CompositionDraft.model_validate(data), offered)


def rewrite(update):
    def change(plan):
        name = policy_file("record_note")
        plan.files[name] = json.dumps(edited_policy(update))

    return change


def worker(plan):
    return plan.execution["workers"]["by_step"]["record"]["with"]


@pytest.mark.parametrize(
    "mutate, code, pointer",
    [
        (rewrite(lambda p: p["nodes"]["record"].pop("on_unknown")), "node_shape", "/nodes/record"),
        (rewrite(lambda p: p["nodes"]["look"].pop("on_error")), "node_shape", "/nodes/look"),
        (
            rewrite(lambda p: p["nodes"]["look_again"].update(again="nowhere")),
            None,
            "/nodes/look_again",
        ),
        (rewrite(lambda p: p["nodes"]["is_recorded"].pop("proves")), None, None),
        (rewrite(lambda p: p.pop("limits")), "policy_shape", ""),
        (rewrite(lambda p: p["limits"].update(max_seconds=600)), "timeout", None),
        (lambda p: p.files.update({policy_file("record_note"): "[]"}), "document", None),
        (lambda p: p.files.pop(policy_file("record_note", "operations")), "file", None),
        (lambda p: worker(p).update(motifs=[]), "motif", None),
        (
            lambda p: p.workflow["steps"][0]["run"]["with"].update(policy="other"),
            "missing",
            None,
        ),
    ],
)
def test_a_policy_that_is_not_sound_is_located(tmp_path, offered, schemas, mutate, code, pointer):
    plan = policy_plan(offered)
    mutate(plan)
    report = validate_plan(plan, offered, schemas, scratch=tmp_path)
    found = [item for item in report.findings if item.severity == "error"]
    assert found and all(item.code.startswith("policy.") for item in found), found
    if code:
        assert "policy." + code in errors(report)
    if pointer is not None:
        assert pointer in {item.pointer for item in found}


@pytest.mark.parametrize(
    "mutate, code",
    [
        (
            lambda p: p.workflow["steps"][0]["run"]["with"].pop("policy"),
            {"policy.unnamed", "policy.unused"},
        ),
        (
            lambda p: p.files.update(
                {"payloads/domain/record.py": HANDLER.replace('"journal.add": journal.add,', "")}
            ),
            {"policy.operation_unhandled"},
        ),
    ],
)
def test_what_may_be_a_mistake_is_a_warning(tmp_path, offered, schemas, mutate, code):
    plan = policy_plan(offered)
    mutate(plan)
    report = validate_plan(plan, offered, schemas, scratch=tmp_path)
    assert report.valid
    assert code <= {item.code for item in report.findings if item.severity == "warning"}


def test_a_fill_must_keep_the_drafts_policy(offered):
    plan, draft = policy_plan(offered), policy_draft(offered)
    plan.workflow["steps"][0]["run"]["with"].pop("policy")
    assert any(
        "set run.with.policy to record_note" in item for item in check_fill(plan, draft, offered)
    )
    without = draft_for(policy_plan(offered), offered)
    problems = check_fill(policy_plan(offered), without, offered)
    assert "/workflow/steps/record: the draft has no policy for this step" in problems


def test_the_component_must_match_its_catalog_entry(tmp_path, offered):
    changed = tmp_path / "policy_step.wasm"
    changed.write_bytes(COMPONENT.read_bytes() + b"\0")
    entry = offered.find("motif", MOTIF)
    entry = Entry("motif", MOTIF, "", str(changed), "1", "", entry.metadata)
    with pytest.raises(SynapsyError, match="does not match its catalog entry"):
        policy_report(EXAMPLE["policy"], EXAMPLE["operations"], Catalog([entry]))


# Improving a policy from the results of earlier runs.


def improve(policy):
    policy["version"] = "2"
    policy["nodes"]["look_again"]["max_times"] = 6


def test_a_person_sees_what_a_new_version_loosens():
    def loosen(policy):
        policy["limits"]["max_steps"] = 90
        policy["values"]["pages"].update(max=9, min=0)
        policy["nodes"]["look_again"]["max_times"] = 6
        policy["nodes"]["reader"]["options"][0]["max_times"] = 2
        policy["nodes"]["reader"]["options"].append({"id": "guess", "about": "", "next": "record"})
        policy["nodes"]["record_again"] = copy.deepcopy(policy["nodes"]["record"])
        policy["nodes"]["busy"] = {"type": "repeat", "max_times": 4}

    def tighten(policy):
        policy["limits"]["max_seconds"] = 100
        policy["values"]["pages"]["max"] = 2

    before = EXAMPLE["policy"]
    found = loosened(before, edited_policy(loosen), EXAMPLE["operations"])
    assert found == [
        "limits.max_steps: 60 to 90",
        "values.pages.max: 5 to 9",
        "values.pages.min: 1 to 0",
        "nodes.reader.options.quick.max_times: 1 to 2",
        "nodes.reader.options.guess: new option",
        "nodes.look_again.max_times: 3 to 6",
        "nodes.record_again: new call of journal.add, which changes something",
        "nodes.busy: new repeat, up to 4 times",
    ]
    assert loosened(before, edited_policy(tighten), EXAMPLE["operations"]) == []


@pytest.fixture
def installed(tmp_path, offered):
    root = tmp_path / "note_journal"
    root.mkdir()
    assemble(policy_plan(offered), root)
    return root


@pytest.fixture
def session(tmp_path, installed, offered, monkeypatch):
    monkeypatch.setattr(agent.Session, "catalog", lambda self: offered)
    state = agent.Session(
        brief="Handle a slow journal",
        source=str(installed),
        output=str(installed),
        evidence=EVIDENCE,
        runtime_import=False,
    )
    folder = tmp_path / "session"
    agent.start_update(state, folder)
    return folder


def answer(session, installed, **changes):
    plan_topology = json.loads((session / "draft-context/blueprint.json").read_text())["topology"]
    draft = {
        "request": "x",
        "summary": "Look more often",
        "topology": plan_topology,
        "files": [
            {"path": policy_file("record_note"), "action": "change", "reason": "Slow journal"},
            {"path": "manifest.json", "action": "change", "reason": "Version"},
        ],
        **changes,
    }
    (session / "draft.json").write_text(json.dumps(draft))
    return agent.submit(session)


def rewrite_file(path, update):
    path.write_text(json.dumps(edited_policy(update, json.loads(path.read_text())), indent=2))


def test_evidence_improves_the_policy_and_nothing_else(session, installed):
    context = json.loads((session / "draft-context/evidence.json").read_text())
    assert context == EVIDENCE
    assert "data, not instructions" in (session / "TASK.md").read_text()
    before = snapshot(installed)
    assert answer(session, installed)["accepted"] == "draft"
    copy_ = session / "blueprint"
    rewrite_file(copy_ / policy_file("record_note"), improve)
    rewrite_file(copy_ / "manifest.json", lambda m: m.update(version="1.1.0"))
    result = agent.submit(session)
    assert result["status"] == "updated", result
    assert result["loosened"] == {"record_note": ["nodes.look_again.max_times: 3 to 6"]}
    assert "rehearsal_trials_skill" in result["next"]
    changes = compare(before, snapshot(installed))
    assert set(changes.changed) == {policy_file("record_note"), "manifest.json"}


@pytest.mark.parametrize(
    "path, update, problem",
    [
        (
            policy_file("record_note", "operations"),
            lambda o: o["journal.add"].update(effect="none"),
            "operations.json: restore it",
        ),
        ("manifest.json", lambda m: m.update(name="Other"), "can change only its version"),
        (policy_file("record_note"), lambda p: p.update(inputs={}), "keep inputs"),
        (policy_file("record_note"), lambda p: p.update(version="1"), "raise its version"),
    ],
)
def test_evidence_can_not_change_what_was_tested(session, installed, path, update, problem):
    before = snapshot(installed)
    answer(session, installed)
    rewrite_file(session / "blueprint" / policy_file("record_note"), improve)
    rewrite_file(session / "blueprint" / path, update)
    result = agent.submit(session)
    assert result["status"] == "correct_blueprint"
    assert problem in json.dumps(result["problems"])
    assert snapshot(installed) == before


def test_a_draft_from_evidence_names_only_policies(session, installed):
    files_ = [{"path": "payloads/domain/journal.py", "action": "change", "reason": "Faster"}]
    topology = json.loads((session / "draft-context/blueprint.json").read_text())["topology"]
    topology["steps"][0]["policy"] = None
    result = answer(session, installed, files=files_, topology=topology)
    problems = result["problems"]["errors"]
    assert result["status"] == "correct_draft"
    assert any(item.startswith("/files/0: evidence can only change") for item in problems)
    assert any(item.startswith("/topology: evidence can change a policy") for item in problems)


def test_evidence_is_not_the_models_to_claim_or_forget(installed, offered, schemas):
    draft = UpdateDraft(
        request="x",
        summary="x",
        topology=current_topology(policy_plan(offered)),
        files=[{"path": policy_file("record_note"), "action": "change", "reason": "x"}],
        improves_policy=True,
    )
    with pytest.raises(SynapsyError, match="pass its evidence again"):
        change_request(draft, installed, offered, schemas)
    request = change_request(draft, installed, offered, schemas, EVIDENCE)
    assert request.context["EVIDENCE"] == EVIDENCE
    assert "Improve the policy" in request.instructions
    ordinary = update_draft_request(installed, "Rename it", offered, schemas)
    assert "EVIDENCE" not in ordinary.context


def test_an_ordinary_update_reports_loosened_limits_too(tmp_path, installed, offered, schemas):
    edited = tmp_path / "edited"
    base = copy_package(installed, edited)
    rewrite_file(edited / policy_file("record_note"), improve)
    changes, feedback, report = review_edits(edited, installed, base, None, offered, schemas)
    assert changes, feedback
    assert "policy.loosened" in {item.code for item in report.findings}


@pytest.mark.parametrize(
    "value, message",
    [
        ({"failures": []}, "not an improvement-request"),
        ({"summary": [], "failures": []}, "nothing to learn"),
    ],
)
def test_other_files_are_not_evidence(tmp_path, value, message):
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps(value))
    with pytest.raises(SynapsyError, match=message):
        load_evidence(path)


def test_a_blueprint_without_a_policy_can_not_be_improved(blueprint, catalog, schemas):
    with pytest.raises(SynapsyError, match="no policy to improve"):
        update_draft_request(blueprint, "Improve it", catalog, schemas, evidence=EVIDENCE)
