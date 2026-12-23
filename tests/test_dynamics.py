"""Workflows that add steps during a run, repair failed ones, and limit what workers reach."""

import copy
import json

import pytest

from synapsy.checks.access import check_access
from synapsy.checks.dependencies import check_air_gap, check_dependencies
from synapsy.create import check_draft, check_fill, draft_request, plan_request, validate_plan
from synapsy.models import AuthoringOptions, BlueprintPlan, CompositionDraft, VerificationReport
from synapsy.schemas import SchemaBundle

from .conftest import draft_for

NOTES = '''"""Match open questions to notes, and search the archive only for the ones left."""

from mn_sdk.blueprint.steps import graph_patch_rejection, receive_input, send_output


def split(questions, notes):
    found = [{"question": q, "note": n} for q in questions for n in notes if q in n]
    return found, [q for q in questions if not any(q in n for n in notes)]


def patch(revision):
    operations = [
        {"op": "remove_edge", "id": "match_to_report"},
        {"op": "add_step", "id": "search_1", "template": "search", "with": {}},
        {"op": "add_edge", "id": "match_to_search", "from": "match", "to": "search_1"},
        {"op": "add_edge", "id": "search_to_report", "from": "search_1", "to": "report"},
    ]
    payload = {
        "patch_id": "archive-1",
        "base_revision": revision,
        "region_id": "gaps",
        "operations": operations,
    }
    return {"type": "workflow_graph_patch", "payload": payload}


def match(context):
    payload = receive_input(context, required_keys=("questions",)).payload
    found, gaps = split(payload["questions"], payload["notes"])
    result = {"answers": found, "gaps": gaps, "archive": payload["archive"]}
    if not gaps:
        return send_output(result)
    rejection = graph_patch_rejection(context)
    revision = rejection["graph_revision"] if rejection else context.graph_revision
    return send_output(result, events=[patch(revision)])


def search(context):
    payload = receive_input(context, required_keys=("gaps",)).payload
    found, gaps = split(payload["gaps"], payload["archive"])
    return send_output({"answers": payload["answers"] + found, "gaps": gaps})


def report(context):
    payload = receive_input(context, required_keys=("answers",)).payload
    data = {"result": {"answers": payload["answers"], "open": payload["gaps"]}}
    return send_output({"report": {"document": {"title": "Notes", "sections": []}, "data": data}})
'''


def handler(name):
    return f'"""Run {name}."""\n\nfrom domain import notes\n\n\ndef run(context, **options):\n    return notes.{name}(context)\n'


def dynamic_plan(catalog) -> BlueprintPlan:
    control = {"retry": {"max_attempts": 3, "backoff_seconds": 1}, "timeout_seconds": 60}

    def step(module):
        return {"run": {"handler": f"domain.{module}"}, "control": dict(control)}

    return BlueprintPlan(
        id="note_search",
        name="Note Search",
        tagline="Answer questions from notes",
        description="Match questions to notes, search the archive for the rest and publish a report.",
        rationale="The archive search is added only when a question has no note.",
        workflow={
            "mode": "dynamic_dag",
            "steps": [
                {"id": "match", **step("match")},
                {"id": "report", **step("report")},
                {"id": "publish"},
            ],
            "edges": [
                {"id": "match_to_report", "from": "match", "to": "report"},
                {"id": "report_to_publish", "from": "report", "to": "publish"},
            ],
            "dynamic": {
                "enabled": True,
                "apply_at": "between_steps",
                "templates": {"search": step("search")},
                "regions": [
                    {
                        "id": "gaps",
                        "strategy": "replace_path",
                        "controller": "match",
                        "exit": "report",
                        "templates": ["search"],
                        "mutable_edges": ["match_to_report"],
                    }
                ],
                "limits": {
                    "max_patches": 2,
                    "max_active_steps": 8,
                    "max_operations_per_patch": 8,
                    "max_instance_input_bytes": 4096,
                },
            },
            "auto_fix": {
                "enabled": True,
                "actions": ["retry", "abort"],
                "max_repairs": 2,
                "max_repairs_per_step": 1,
                "advisor": {
                    "instructions": "Retry a lost worker. Abort when a required field is missing.",
                    "timeout_seconds": 60,
                },
            },
        },
        execution={
            "mode": "compiled",
            "type": "batch",
            "defaults": {
                "worker": {
                    "uses": "mn-motifs.worker_python_docker@1",
                    "with": {
                        "image": "localhost/mirror-neuron/note_search:1.0.0",
                        "upload_paths": [{"source": "domain", "target": "domain"}],
                    },
                }
            },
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
        config={"inputs": {"payload": {"questions": [], "notes": [], "archive": []}}},
        dependencies={
            "packages": [
                {
                    "type": "pip",
                    "source": "gar",
                    "name": "mn-sdk",
                    "version": catalog.find("package", "mn-sdk").version,
                    "extras": ["blueprint-blocks", "models"],
                }
            ]
        },
        extensions={
            "mn.blocks": {
                "document": {
                    "steps": {
                        "publish": {
                            "uses": "mn.blocks.report_publication@1",
                            "config": {"artifact_ids": ["result"]},
                            "inputs": {
                                "report": {
                                    "$ref": "upstream",
                                    "step_id": "report",
                                    "path": ["report"],
                                }
                            },
                            "limits": {"max_calls": 1, "timeout_seconds": 30},
                        }
                    }
                }
            },
            "mn.llm": {
                "document": {
                    "enabled": True,
                    "default_config": "primary",
                    "configs": {"primary": {"model": "default", "timeout_seconds": 60}},
                    "strict_json": True,
                }
            },
        },
        files={
            "payloads/docker_worker/Dockerfile": "FROM python:3.12-slim-bookworm\nWORKDIR /mn/job/runtime\n",
            "payloads/domain/notes.py": NOTES,
            **{f"payloads/domain/{n}.py": handler(n) for n in ("match", "search", "report")},
            "tests/test_notes.py": "def test_contract():\n    assert True\n",
        },
        sandbox="Handlers compare text in the declared container, without network or shell access.",
    )


def dynamic_draft(catalog, options=None, **identity) -> CompositionDraft:
    data = draft_for(dynamic_plan(catalog), catalog, **identity).model_dump()
    steps = data["topology"]["steps"]
    steps[1]["needs"], steps[2]["needs"] = ["match"], ["report"]
    data["topology"]["dynamic"] = {
        "reason": "Only open questions need the archive",
        "templates": [{"id": "search", "purpose": "Search the archive"}],
        "regions": [
            {
                "id": "gaps",
                "strategy": "replace_path",
                "controller": "match",
                "exit": "report",
                "templates": ["search"],
            }
        ],
    }
    data["topology"]["auto_fix"] = {"reason": "Workers can stop", "actions": ["retry", "abort"]}
    data["options"] = (options or AuthoringOptions()).model_dump()
    return CompositionDraft.model_validate(data)


def errors(report):
    return {finding.code for finding in report.findings if finding.severity == "error"}


def test_dynamic_plan_preserves_its_draft_and_verifies(tmp_path, catalog, schemas):
    plan, draft = dynamic_plan(catalog), dynamic_draft(catalog)
    assert check_draft(draft, catalog) == []
    assert check_fill(plan, draft, catalog) == []
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert report.passes(strict=True), report.to_dict()["findings"]
    assert (report.metrics["dynamic"], report.metrics["auto_fix"]) == (True, True)


def region(plan, **changes):
    plan.workflow["dynamic"]["regions"][0].update(changes)


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda p: p.workflow.update(mode="static_dag"), "dynamic.mode"),
        (lambda p: p.workflow["dynamic"].update(apply_at="any_time"), "dynamic.apply_at"),
        (lambda p: p.workflow["dynamic"].update(templates={}), "dynamic.templates"),
        (lambda p: p.workflow["dynamic"]["limits"].update(max_patches=0), "dynamic.limits"),
        (lambda p: region(p, controller="ghost"), "dynamic.controller"),
        (
            lambda p: p.workflow["dynamic"]["templates"]["search"].update(run="search"),
            "dynamic.template",
        ),
    ],
)
def test_unbounded_or_dangling_changes_are_rejected(tmp_path, catalog, schemas, mutate, code):
    plan = dynamic_plan(catalog)
    mutate(plan)
    assert code in errors(validate_plan(plan, catalog, schemas, scratch=tmp_path))


def without(name):
    def update(data):
        data["topology"][name] = None

    return update


@pytest.mark.parametrize(
    "options, update, location",
    [
        (AuthoringOptions(dynamic=False), lambda d: None, "/topology/dynamic: the user disabled"),
        (AuthoringOptions(dynamic=True), without("dynamic"), "/topology/dynamic: the user requ"),
        (AuthoringOptions(auto_fix=False), lambda d: None, "/topology/auto_fix: the user disabled"),
        (AuthoringOptions(auto_fix=True), without("auto_fix"), "/topology/auto_fix: the user requ"),
    ],
)
def test_the_user_decides_whether_a_run_may_change(catalog, options, update, location):
    data = dynamic_draft(catalog, options).model_dump()
    update(data)
    problems = check_draft(CompositionDraft.model_validate(data), catalog)
    assert any(item.startswith(location) for item in problems), problems


def test_dynamic_instructions_are_sent_only_when_needed(catalog, plan):
    schemas = SchemaBundle()
    fixed = plan_request(draft_for(plan, catalog), catalog, schemas).instructions
    adaptive = plan_request(dynamic_draft(catalog), catalog, schemas).instructions
    assert "workflow_graph_patch" not in fixed
    assert "workflow_graph_patch" in adaptive and "workflow.auto_fix" in adaptive


# Workers: what they build, receive and may reach.


def worker(plan):
    return plan.execution["defaults"]["worker"]["with"]


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda p: p.files.pop("payloads/docker_worker/Dockerfile"), "execution.docker_build"),
        (lambda p: worker(p).pop("upload_paths"), "source.not_uploaded"),
        (
            lambda p: p.workflow["steps"][0]["run"].update(handler="domain.match:run"),
            "source.handler_reference",
        ),
        (lambda p: worker(p).update(agent_skills=["research"]), "access.wasm_only"),
        (lambda p: worker(p).update(policy={"network": {"everything": True}}), "access.policy"),
        (
            lambda p: worker(p).update(
                policy={"network": {"hosts": [{"host": "printer.local", "port": 80}]}}
            ),
            "access.policy_host",
        ),
        (
            lambda p: p.execution["defaults"]["worker"].update(
                uses="mn-motifs.worker_python_host@1"
            ),
            "execution.renamed",
        ),
    ],
)
def test_a_worker_that_could_not_run_is_rejected(tmp_path, catalog, schemas, mutate, code):
    plan = dynamic_plan(catalog)
    mutate(plan)
    assert code in errors(validate_plan(plan, catalog, schemas, scratch=tmp_path))


def test_a_built_image_must_not_replace_its_base(tmp_path, catalog, schemas):
    plan = dynamic_plan(catalog)
    worker(plan)["image"] = "python:3.12-slim-bookworm"
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert "execution.docker_image" in {finding.code for finding in report.findings}


def test_python_placement_options_have_one_home(tmp_path, catalog, schemas):
    plan = dynamic_plan(catalog)
    with_ = plan.execution["defaults"].pop("worker")["with"]
    group = {
        "steps": ["match", "report", "publish", "search"],
        "with": {"upload_paths": with_["upload_paths"]},
        "python_placements": {"docker_worker": {"image": with_["image"]}, "native": {}},
    }
    plan.execution["workers"] = {"groups": [group]}
    assert validate_plan(plan, catalog, schemas, scratch=tmp_path).valid
    group["with"]["image"] = with_["image"]  # Now both shared and specific to one placement.
    assert "execution.placement" in errors(validate_plan(plan, catalog, schemas, scratch=tmp_path))


# Public skills: only the SDK's whitelist, only what the user allows.


def with_skill(catalog, name):
    plan, entry = dynamic_plan(catalog), catalog.find("public_skill", name)
    metadata = copy.deepcopy(entry.metadata)
    plan.dependencies["skills"] = [metadata["dependency"], *metadata["requires"]]
    data = dynamic_draft(catalog, AuthoringOptions(public_skills=[name])).model_dump()
    data["selections"].append(
        {"kind": "public_skill", "id": name, "version": entry.version, "reason": "Method"}
    )
    data["topology"]["steps"][0]["public_skills"] = [name]
    return plan, data


def test_an_allowed_public_skill_is_declared_exactly(tmp_path, catalog, schemas):
    plan, data = with_skill(catalog, "research")
    draft = CompositionDraft.model_validate(data)
    assert check_draft(draft, catalog) == []
    assert check_fill(plan, draft, catalog) == []
    assert validate_plan(plan, catalog, schemas, scratch=tmp_path).passes(strict=True)
    assert "MN_AGENT_SKILLS_DIR" in plan_request(draft, catalog, schemas).instructions
    plan.dependencies["skills"][0]["ref"] = "b" * 40
    assert check_fill(plan, draft, catalog)
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    assert "dependency.public_skill_ref" in {finding.code for finding in report.findings}


def test_a_public_skill_needs_the_users_permission(catalog):
    _, data = with_skill(catalog, "research")
    data["options"]["public_skills"] = []
    problems = check_draft(CompositionDraft.model_validate(data), catalog)
    assert "/selections: public skill research is not in options.public_skills" in problems
    data["topology"]["steps"][0]["public_skills"] = []
    data["options"]["public_skills"] = ["research"]
    problems = check_draft(CompositionDraft.model_validate(data), catalog)
    assert "/selections: no step uses the public skill research" in problems


def test_the_model_sees_only_allowed_public_skills(catalog):
    def offered(options):
        request = draft_request("Research a question", catalog, options=options)
        entries = request.context["CATALOG"]
        return [item["id"] for item in entries if item["kind"] == "public_skill"]

    assert offered(AuthoringOptions()) == []
    assert offered(AuthoringOptions(public_skills=["research"])) == ["research"]


def test_a_skill_with_npm_commands_needs_a_worker_that_builds_them(tmp_path, catalog, schemas):
    plan, _ = with_skill(catalog, "agent-browser")
    assert validate_plan(plan, catalog, schemas, scratch=tmp_path).valid
    plan.execution["defaults"]["worker"] = {
        "uses": "mn-motifs.worker_python_native@1",
        "with": {
            "stereotype": ["blueprint_native_worker"],
            "upload_paths": [{"source": "domain", "target": "domain"}],
        },
    }
    assert "execution.npm_worker" in errors(validate_plan(plan, catalog, schemas, scratch=tmp_path))


def test_a_generated_worker_cannot_load_skills_while_it_runs(tmp_path, catalog, schemas):
    plan, data = with_skill(catalog, "research")
    plan.dependencies["dynamic_skills"] = {"enabled": True, "allow": ["pdf", "unreviewed"]}
    problems = check_fill(plan, CompositionDraft.model_validate(data), catalog)
    assert any(item.startswith("/dependencies/dynamic_skills: remove it") for item in problems)
    report = validate_plan(plan, catalog, schemas, scratch=tmp_path)
    found = {item.code: item.pointer for item in report.findings if item.severity == "warning"}
    assert report.valid
    assert found["dependency.dynamic_skill"] == "/dynamic_skills/allow/1"
    assert "dependency.dynamic_skills_unused" in found
    plan.dependencies["dynamic_skills"] = {"enabled": True}
    assert "schema.dependencies" in errors(validate_plan(plan, catalog, schemas, scratch=tmp_path))


def test_a_wasm_step_loads_skills_only_when_the_blueprint_allows_it(catalog, schemas):
    options = {
        "wasm_component": "wasm/worker.wasm",
        "wasm_capabilities": ["agent-skills.load", "agent-skills.run"],
    }

    def codes(dependencies):
        report = VerificationReport(blueprint=".", schema_source="test")
        execution = {"workers": {"by_step": {"work": {"with": options}}}}
        check_access("work", options, dependencies, execution, schemas, report, "execution.json")
        check_dependencies(dependencies, execution, catalog, report, "dependencies.json", "")
        return [item.code for item in report.findings]

    assert codes({"dynamic_skills": {"enabled": True, "allow": ["pdf"]}}) == []
    for off in ({}, {"dynamic_skills": {"enabled": False, "allow": ["pdf"]}}):
        assert codes(off) == ["access.dynamic_skills"]


def test_an_air_gapped_blueprint_uses_only_offline_skills(schemas):
    def severity(record, field="skills"):
        report = VerificationReport(blueprint=".", schema_source="test")
        check_air_gap({field: [record]}, schemas.air_gapped, report, "dependencies.json")
        return report.findings[0].severity if report.findings else None

    browser = {"type": "pip", "source": "gar", "name": "mirrorneuron-web-browser-skill"}
    analysis = {"type": "wit", "source": "skill", "name": "text_analysis_skill"}
    public = {"type": "agent_skill", "source": "github", "name": "research"}
    package = {"type": "npm", "source": "npm", "name": "left-pad"}
    assert severity(browser) == "error"
    assert severity({**browser, "air-gapped": True}) == "error"  # The SDK's value wins.
    assert severity(analysis) is None
    assert severity({**analysis, "air-gapped": False}) == "error"
    assert severity(package) == "error"
    assert severity({**package, "air-gapped": True}) is None
    assert severity(public) == "warning"  # Its own SKILL.md may carry the value.
    assert severity({**public, "air-gapped": False}) == "error"
    assert severity({"type": "pip", "source": "gar", "name": "mn-sdk"}, "packages") is None


def test_an_author_may_mark_an_allowed_skill_air_gapped(catalog):
    plan, data = with_skill(catalog, "research")
    plan.dependencies["skills"][0]["air-gapped"] = True
    assert check_fill(plan, CompositionDraft.model_validate(data), catalog) == []


def test_the_bundled_whitelist_is_pinned(catalog):
    skills = catalog.of_kind("public_skill")
    assert len(skills) == 25
    for entry in skills:
        record = entry.metadata["dependency"]
        assert (record["type"], record["source"]) == ("agent_skill", "github")
        assert len(record["ref"]) == 40 and entry.description and entry.metadata["license"]
        json.dumps(entry.metadata)
