"""Two-stage composition: a reviewable draft, then a plan that must preserve it."""

import json

import pytest
from typer.testing import CliRunner

from synapsy.catalog import Entry
from synapsy.cli import app
from synapsy.create import (
    CreationError,
    check_draft,
    check_fill,
    compose_draft,
    compose_with_model,
    draft_request,
    fill_draft,
)
from synapsy.io import SynapsyError
from synapsy.models import CompositionDraft

from .conftest import draft_for


class Responses:
    def __init__(self, *responses):
        self.responses, self.calls = iter(responses), []

    def complete(self, messages, **kwargs):
        self.calls.append(list(messages))
        return next(self.responses)


def changed(draft, update):
    data = draft.model_dump()
    update(data)
    return CompositionDraft.model_validate(data)


def test_offline_plan_has_a_valid_matching_draft(plan, catalog):
    draft = draft_for(plan, catalog)
    assert check_draft(draft, catalog) == []
    assert check_fill(plan, draft, catalog) == []


@pytest.mark.parametrize(
    "update, location",
    [
        (lambda d: d["selections"][0].update(id="mn.blocks.unknown@1"), "/selections/0/id"),
        (lambda d: d["selections"][-1].update(version="99"), "/version"),
        (lambda d: d["selections"].append(dict(d["selections"][0])), "more than once"),
        (lambda d: d["topology"]["steps"][0].update(uses="mn.blocks.approval_gate@1"), "/uses"),
        (lambda d: d["topology"]["steps"][0].update(uses="anything"), "/topology/steps/0/uses"),
        (lambda d: d["topology"]["steps"][1].update(needs=["missing"]), "unknown dependency"),
        (lambda d: d["topology"]["steps"][0].update(needs=["publish"]), "cycle"),
        (
            lambda d: d["topology"]["steps"][1].update(implementation="handler", uses="x"),
            "handler steps",
        ),
    ],
)
def test_draft_problems_are_located(plan, catalog, update, location):
    problems = check_draft(changed(draft_for(plan, catalog), update), catalog)
    assert any(location in problem for problem in problems), problems


def test_motif_steps_must_bind_every_slot(catalog):
    from .test_motifs import motif_plan

    draft = draft_for(motif_plan(catalog), catalog)
    assert check_draft(draft, catalog) == []
    unbound = changed(draft, lambda d: d["topology"]["motifs"][0]["slots"].pop("join"))
    problems = check_draft(unbound, catalog)
    assert any("bind exactly these slots" in item for item in problems)
    assert any("not bound to a motif slot" in item for item in problems)


@pytest.mark.parametrize(
    "mutate, location",
    [
        (lambda p: p.workflow["steps"].pop(), "/workflow/steps"),
        (lambda p: p.workflow["steps"][1].update(needs=[]), "/workflow/steps/publish/needs"),
        (
            lambda p: (
                p.extensions["mn.blocks"]
                .document["steps"]["assess"]
                .update(uses="mn.blocks.independent_review@1")
            ),
            "/extensions/mn.blocks/steps/assess",
        ),
        (lambda p: setattr(p, "id", "other_id"), "/id"),
    ],
)
def test_fill_must_preserve_the_reviewed_draft(plan, catalog, mutate, location):
    draft = draft_for(plan, catalog, id=plan.id)
    filled = plan.model_copy(deep=True)
    mutate(filled)
    assert any(item.startswith(location) for item in check_fill(filled, draft, catalog))


def test_draft_identity_and_brief_belong_to_the_user(plan, catalog):
    proposed = draft_for(plan, catalog, id="model_chosen", name="Model Name")
    client = Responses(proposed.model_dump_json())
    draft = compose_draft(
        "The user's brief", client, catalog, constraints={"id": "user_id", "name": None}
    )
    assert (draft.id, draft.name, draft.brief) == ("user_id", "Model Name", "The user's brief")


def test_draft_repair_feeds_back_located_catalog_problems(plan, catalog):
    good = draft_for(plan, catalog)
    bad = changed(good, lambda d: d["selections"][0].update(id="mn.blocks.unknown@1"))
    client = Responses(bad.model_dump_json(), good.model_dump_json())
    assert compose_draft("Assess", client, catalog, attempts=2) == good.model_copy(
        update={"brief": "Assess"}
    )
    assert "/selections/0/id" in client.calls[1][-1]["content"]


def test_strict_composition_repairs_warnings(tmp_path, plan, catalog, schemas):
    draft = draft_for(plan, catalog)
    untested = plan.model_copy(deep=True)
    untested.files.pop("tests/test_output_contract.py")
    lenient = fill_draft(
        draft, Responses(untested.model_dump_json()), catalog, schemas=schemas, scratch=tmp_path
    )
    assert "tests/test_output_contract.py" not in lenient.files
    client = Responses(untested.model_dump_json(), plan.model_dump_json())
    strict = fill_draft(
        draft, client, catalog, schemas=schemas, strict=True, attempts=2, scratch=tmp_path
    )
    assert "tests/test_output_contract.py" in strict.files
    assert "tests.missing" in client.calls[1][-1]["content"]


def test_each_stage_has_its_own_bounded_budget(tmp_path, plan, catalog, schemas):
    draft = draft_for(plan, catalog)
    client = Responses(draft.model_dump_json(), "{}", "{}")
    with pytest.raises(CreationError, match="No valid composition plan after 2"):
        compose_with_model("Assess", client, catalog, schemas=schemas, scratch=tmp_path)
    assert len(client.calls) == 3


def test_fill_rejects_a_draft_that_no_longer_matches_the_catalog(tmp_path, plan, catalog):
    stale = changed(draft_for(plan, catalog), lambda d: d["selections"][-1].update(version="0"))
    with pytest.raises(SynapsyError, match="does not match the catalog"):
        fill_draft(stale, Responses(), catalog, scratch=tmp_path)


runner = CliRunner()


@pytest.fixture
def model_cli(tmp_path, monkeypatch):
    model_file = tmp_path / "model.json"
    model_file.write_text(
        json.dumps(
            {
                "provider": {
                    "local": {
                        "options": {"baseURL": "http://localhost:8000/v1"},
                        "models": {"configured-model": {}},
                    }
                }
            }
        )
    )
    clients = []

    def install(*responses):
        client = Responses(*responses)
        clients.append(client)
        monkeypatch.setattr("synapsy.cli.model_client", lambda config: client)
        return client

    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    args = ["--model-config", str(model_file), "--workspace", str(workspace), "-f", "json"]
    return install, args


def test_cli_reviews_a_draft_then_resumes_it(tmp_path, plan, catalog, model_cli):
    install, args = model_cli
    draft = draft_for(plan, catalog)
    client = install(draft.model_dump_json())
    review = tmp_path / "review.draft.json"
    result = runner.invoke(
        app, ["create", "Assess evidence", "--plan-only", "-o", str(review), *args]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["draft"]["selections"]
    assert len(client.calls) == 1
    saved = json.loads(review.read_text())
    assert saved["draft_version"] == "synapsy.draft.v1" and saved["brief"] == "Assess evidence"

    client = install(plan.model_dump_json())
    output = tmp_path / "blueprint"
    result = runner.invoke(app, ["create", "--plan", str(review), "-o", str(output), *args])
    assert result.exit_code == 0, result.output
    assert len(client.calls) == 1 and "stage 2 of 2" in client.calls[0][0]["content"]
    assert json.loads((output / ".synapsy/draft.json").read_text()) == saved

    install(plan.model_dump_json())
    full = tmp_path / "full.plan.json"
    result = runner.invoke(
        app, ["create", "--plan", str(review), "--plan-only", "-o", str(full), *args]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(full.read_text())["plan_version"] == "synapsy.plan.v1"


def test_cli_source_rules_for_drafts_and_plans(tmp_path, plan, catalog, model_cli):
    _, args = model_cli
    workspace = args[args.index("--workspace") + 1]
    draft_file = tmp_path / "d.json"
    draft_file.write_text(draft_for(plan, catalog).model_dump_json())
    plan_file = tmp_path / "p.json"
    plan_file.write_text(plan.model_dump_json())
    result = runner.invoke(
        app,
        ["create", "--plan", str(draft_file), "-o", str(tmp_path / "x"), "--workspace", workspace],
    )
    assert result.exit_code == 2 and "needs --model-config" in result.output
    result = runner.invoke(
        app, ["create", "--plan", str(plan_file), "-o", str(tmp_path / "y"), *args]
    )
    assert result.exit_code == 2
    assert "full --plan is used unchanged" in json.loads(result.stdout)["error"]


def test_a_draft_cannot_select_an_unpublished_skill(plan, catalog):
    skill = Entry(
        "skill", "mn-waiting-skill", "", "", "", "mn-waiting-skill", {"unpublished": True}
    )
    catalog.entries.append(skill)
    data = draft_for(plan, catalog).model_dump()
    data["selections"].append(
        {"kind": "skill", "id": skill.id, "version": "", "reason": "It fits the brief"}
    )
    problems = check_draft(CompositionDraft.model_validate(data), catalog)
    assert any("mn-waiting-skill is not published yet" in problem for problem in problems)
    request = draft_request("Assess supplied incident evidence", catalog)
    assert skill.id not in json.dumps(request.context)
