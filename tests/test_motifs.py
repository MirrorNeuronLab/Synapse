"""Workflow and handler motifs, checked statically with the SDK's expansion rules."""

import json

import pytest

from synapsy.checks.motifs import check_motifs
from synapsy.create import CreationError, compose_with_model, create_blueprint, validate_plan
from synapsy.models import BlueprintPlan, VerificationReport

from .conftest import draft_for

QUEUE = "mn-motifs.entity_queue@1"
FAN_OUT = "mn-motifs.plan_fan_out_join@1"


def pin(catalog, reference):
    identifier = reference.rpartition("@")[0]
    entry = catalog.find("motif", identifier)
    return {"uses": reference, "sha256": entry.metadata["sha256"]}


def motif_plan(catalog) -> BlueprintPlan:
    outputs = {"result": {"$ref": "flow_output"}}
    return BlueprintPlan(
        id="motif_review",
        name="Motif Review",
        tagline="Plan, fan out to specialists, and reconcile",
        description="Plan a review, run two specialists in parallel and reconcile their results.",
        rationale="Recomposes mn-motifs.plan_fan_out_join@1 with domain handlers.",
        references=[FAN_OUT, QUEUE],
        workflow={
            "steps": [
                {"id": step, "run": {"with": {"outputs": outputs}}}
                for step in ("plan", "work", "join")
            ],
            "motifs": [
                {
                    **pin(catalog, FAN_OUT),
                    "bindings": {
                        "plan": {"step": "plan", "agents": ["planner"]},
                        "work": {"step": "work", "agents": ["first", "second"]},
                        "join": {"step": "join", "agents": ["reconciler"]},
                    },
                }
            ],
        },
        execution={
            "mode": "compiled",
            "agents": {
                "registry": {
                    agent: {"handler": "agents.review"}
                    for agent in ("planner", "first", "second", "reconciler")
                }
            },
            "defaults": {
                "worker": {
                    "uses": "mn-motifs.worker_python_native@1",
                    "with": {"stereotype": ["blueprint_native_worker"]},
                }
            },
            "workers": {"by_step": {"work": {"with": {"motifs": [QUEUE]}}}},
        },
        contracts={
            "outputs": {
                "primary": {
                    "id": "result",
                    "path": "result.json",
                    "required": True,
                    "schema": {"type": "object"},
                }
            }
        },
        dependencies={
            "packages": [
                {
                    "type": "pip",
                    "source": "gar",
                    "name": "mn-sdk",
                    "version": catalog.find("package", "mn-sdk").version,
                    "extras": [],
                }
            ],
            "motifs": [pin(catalog, QUEUE)],
        },
        files={
            "payloads/agents/review.py": "from mn_sdk.blueprint.steps import receive_input, send_output\n\n\ndef run(context, **options):\n    return send_output({'result': receive_input(context).payload})\n",
            "tests/test_review.py": "def test_contract():\n    assert True\n",
        },
        sandbox="Handlers run in the selected native worker; they perform no shell or network actions.",
    )


def codes(report):
    return {finding.code for finding in report.findings if finding.severity == "error"}


def test_motif_blueprint_is_created_and_verified(tmp_path, catalog, schemas):
    report = create_blueprint(
        motif_plan(catalog), tmp_path / "out", catalog=catalog, schemas=schemas, strict=True
    )
    assert report.passes(strict=True)
    assert report.metrics["motif_bound_steps"] == 3
    assert (report.metrics["entry_steps"], report.metrics["terminal_steps"]) == (["plan"], ["join"])
    workflow = json.loads((tmp_path / "out/workflow.json").read_text())
    assert workflow["motifs"][0]["uses"] == FAN_OUT


def bind(plan, slot, **changes):
    plan.workflow["motifs"][0]["bindings"][slot].update(changes)


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda p: p.workflow["motifs"][0].update(sha256="0" * 64), "motif.digest"),
        (lambda p: p.workflow["motifs"][0].update(uses="mn-motifs.unknown@1"), "motif.unknown"),
        (lambda p: p.workflow["motifs"][0].update(uses=QUEUE), "motif.unknown"),
        (lambda p: p.workflow["motifs"][0]["bindings"].pop("join"), "motif.bindings"),
        (lambda p: bind(p, "join", agents=["ghost"]), "motif.agent"),
        (lambda p: bind(p, "plan", agents=["planner", "first"]), "motif.slot"),
        (lambda p: bind(p, "work", options={"fan": 2}), "motif.slot"),
        (lambda p: bind(p, "join", step="missing"), "motif.unknown_step"),
        (lambda p: bind(p, "join", step="work"), "motif.duplicate_step"),
        (
            lambda p: p.workflow["steps"][0]["run"].update(handler="agents.review"),
            "motif.step_run",
        ),
        (lambda p: p.workflow["steps"][2]["run"]["with"].pop("outputs"), "motif.step_run"),
        (lambda p: p.dependencies.update(motifs=[]), "motif.undeclared"),
        (
            lambda p: p.dependencies["motifs"].append(dict(p.dependencies["motifs"][0])),
            "motif.duplicate",
        ),
        (
            lambda p: p.dependencies["motifs"][0].update(uses=FAN_OUT),
            "motif.unknown",
        ),
    ],
)
def test_invalid_motif_bindings_are_located(tmp_path, catalog, schemas, mutate, code):
    plan = motif_plan(catalog)
    mutate(plan)
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert code in codes(report)
    finding = next(item for item in report.findings if item.code == code)
    assert finding.path in {"workflow.json", "execution.json", "dependencies.json"}
    assert finding.pointer


def test_choice_and_child_round_options_follow_sdk_limits(tmp_path, catalog, schemas):
    plan = motif_plan(catalog)
    plan.workflow["steps"] = plan.workflow["steps"][:2]
    plan.workflow["motifs"] = [
        {
            **pin(catalog, "mn-motifs.conditional_branch@1"),
            "bindings": {
                "branch": {
                    "step": "plan",
                    "agents": ["planner", "first"],
                    "options": {"path": "payload.mode", "cases": ["low"]},
                }
            },
        },
        {
            **pin(catalog, "mn-motifs.failure_fallback@1"),
            "bindings": {"attempt": {"step": "work", "agents": ["second", "reconciler"]}},
        },
    ]
    plan.execution["workers"] = {}
    plan.dependencies.pop("motifs")
    assert validate_plan(plan, catalog, schemas, scratch=tmp_path).valid
    choice = plan.workflow["motifs"][0]["bindings"]["branch"]
    choice["options"]["cases"] = ["low", "low"]
    assert "motif.slot" in codes(validate_plan(plan, catalog, schemas, scratch=tmp_path))
    choice["options"] = {"path": "payload.mode", "cases": ["low"], "join": "work"}
    assert "motif.slot" in codes(validate_plan(plan, catalog, schemas, scratch=tmp_path))
    plan.workflow["motifs"] = [
        {
            **pin(catalog, "mn-motifs.bounded_child_rounds@1"),
            "bindings": {
                "rounds": {
                    "step": "plan",
                    "agents": ["first", "planner", "second"],
                    "options": {"max_rounds": 21, "max_steps_per_round": 3},
                },
                "summarize": {"step": "work", "agents": ["reconciler"]},
            },
        }
    ]
    assert "motif.slot" in codes(validate_plan(plan, catalog, schemas, scratch=tmp_path))
    plan.workflow["motifs"][0]["bindings"]["rounds"]["options"]["max_rounds"] = 2
    assert validate_plan(plan, catalog, schemas, scratch=tmp_path).valid


def test_motifs_cannot_double_as_block_steps(tmp_path, catalog, schemas, plan):
    plan.workflow["steps"][0]["run"] = {"with": {"outputs": {"result": {"$ref": "flow_output"}}}}
    plan.workflow["motifs"] = [
        {
            **pin(catalog, "mn-motifs.work_publish@1"),
            "bindings": {
                "work": {"step": "assess", "agents": ["worker"]},
                "publish": {"step": "publish", "agents": ["worker"]},
            },
        }
    ]
    plan.execution["agents"]["registry"] = {"worker": {"handler": "agents.review"}}
    assert "motif.block_conflict" in codes(validate_plan(plan, catalog, schemas, scratch=tmp_path))


class Responses:
    def __init__(self, *responses):
        self.responses, self.calls = iter(responses), []

    def complete(self, messages, **kwargs):
        self.calls.append(messages)
        return next(self.responses)


def catalog_context(prompt):
    return json.loads(prompt.split("\nCATALOG\n", 1)[1].split("\nCANONICAL ROLE SCHEMAS\n")[0])


def test_planner_sees_motif_graphs_and_reference_role_documents(tmp_path, catalog, schemas):
    plan = motif_plan(catalog)
    draft = draft_for(plan, catalog)
    client = Responses(draft.model_dump_json(), plan.model_dump_json())
    brief = "Fork join demo that runs parallel workers and joins them"
    actual = compose_with_model(
        brief, client, catalog, schemas=schemas, attempts=1, strict=True, scratch=tmp_path
    )
    assert actual.workflow == plan.workflow
    assert FAN_OUT in actual.references
    draft_context = catalog_context(client.calls[0][0]["content"])
    motifs = {entry["id"]: entry for entry in draft_context if entry["kind"] == "motif"}
    assert len(motifs) >= 7
    graph = motifs["mn-motifs.plan_fan_out_join"]["graph"]
    assert graph["steps"][1]["flow"] == "parallel"
    assert any(entry["kind"] == "blueprint" and entry.get("outline") for entry in draft_context), (
        "relevant reference blueprints show the outline of their workflow"
    )
    # Stage 1 sees block purposes; full block schemas wait for the selected blocks in stage 2.
    assert all("config_schema" not in json.dumps(e) for e in draft_context if e["kind"] == "block")
    fill = client.calls[1][0]["content"]
    assert "workflow.motifs" in fill
    assert not [entry for entry in catalog_context(fill) if entry["kind"] == "block"]


def explicit(catalog, name, step, agents, *, edges=(), **extra):
    """Bind an explicit motif directly to workflow steps, as the SDK expands it."""
    slot = catalog.find("motif", f"mn-motifs.{name}").metadata["graph"]["steps"][0]["slot"]
    graph = catalog.find("motif", f"mn-motifs.{name}").metadata["graph"]
    binding = {"step": step, "agents": agents, **extra}
    workflow = {
        "steps": [{"id": item} for item in ("start", "left", "right", "merge")],
        "edges": [dict(zip(("from", "to"), edge, strict=True)) for edge in edges],
        "motifs": [
            {
                **pin(catalog, f"mn-motifs.{name}@1"),
                "bindings": {
                    item["slot"]: binding if item["slot"] == slot else {"step": "x", "agents": []}
                    for item in graph["steps"]
                },
            }
        ],
    }
    report = VerificationReport("b", "test")
    expansion = check_motifs(workflow, {"mode": "explicit"}, {}, catalog, report, "workflow.json")
    return expansion, codes(report)


CASES = {"options": {"path": "mode", "cases": ["a"], "join": "merge"}}


def test_explicit_motifs_generate_their_edges(catalog):
    expansion, errors = explicit(catalog, "conditional_branch", "start", ["left", "right"], **CASES)
    assert not errors
    assert set(expansion.edges) == {
        ("start", "left"),
        ("start", "right"),
        ("left", "merge"),
        ("right", "merge"),
    }
    expansion, errors = explicit(catalog, "failure_fallback", "start", ["right", "merge"])
    assert not errors
    assert set(expansion.edges) == {("start", "right"), ("start", "merge"), ("right", "merge")}


@pytest.mark.parametrize(
    "arguments,extra,code",
    [
        (("plan_fan_out_join", "start", ["left"]), {}, "motif.compiled_only"),
        (("failure_fallback", "start", ["left"]), {}, "motif.slot"),
        (("failure_fallback", "start", ["left", "left"]), {}, "motif.roles"),
        (("failure_fallback", "start", ["left", "gone"]), {}, "motif.unknown_step"),
        (
            ("failure_fallback", "start", ["left", "merge"]),
            {"edges": [("left", "merge")]},
            "motif.edge_exists",
        ),
        (("conditional_branch", "start", ["left", "merge"]), CASES, "motif.roles"),
        (
            ("conditional_branch", "start", ["left", "right"]),
            {"options": {"path": "mode", "cases": ["a"]}},
            "motif.slot",
        ),
    ],
)
def test_invalid_explicit_motifs_are_refused(catalog, arguments, extra, code):
    _, errors = explicit(catalog, *arguments, **extra)
    assert errors == {code}


@pytest.mark.parametrize(
    "cases",
    [
        ["same", "same"],
        [{"name": "a"}, "other"],
        [["a"], "other"],
    ],
)
def test_invalid_choice_values_with_the_correct_number_of_agents(catalog, cases):
    # Three agents satisfy two cases plus the default. Only the case values are invalid.
    plan = motif_plan(catalog)
    plan.workflow["motifs"] = [
        {
            **pin(catalog, "mn-motifs.conditional_branch@1"),
            "bindings": {
                "branch": {
                    "step": "plan",
                    "agents": ["planner", "first", "second"],
                    "options": {"path": "payload.mode", "cases": cases},
                }
            },
        }
    ]
    report = VerificationReport("b", "test")
    check_motifs(plan.workflow, plan.execution, {}, catalog, report, "workflow.json")
    assert codes(report) == {"motif.slot"}
    finding = next(item for item in report.findings if item.code == "motif.slot")
    assert finding.path == "workflow.json"
    assert finding.pointer.startswith("/motifs/0/bindings/branch")


def test_conflicting_motif_ownership_prevents_publication(tmp_path, catalog, schemas):
    plan = motif_plan(catalog)
    plan.workflow["motifs"].append(
        {
            **pin(catalog, "mn-motifs.failure_fallback@1"),
            "bindings": {"attempt": {"step": "work", "agents": ["first", "second"]}},
        }
    )
    output = tmp_path / "conflict"
    with pytest.raises(CreationError) as error:
        create_blueprint(plan, output, catalog=catalog, schemas=schemas, strict=True)
    assert "motif.duplicate_step" in codes(error.value.report)
    assert not output.exists()
    assert not list(tmp_path.glob(".synapsy-create-*"))
