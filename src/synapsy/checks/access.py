"""Check what each worker may reach: skill whitelists, host grants and sandbox policy."""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from ..io import pointer
from ..models import VerificationReport
from ..schemas import SchemaBundle, schema_message

NATIVE, DOCKER, WASM = "native", "docker_worker", "wasmtime"
# Host calls Core grants to a Wasm worker (MirrorNeuron.Sandbox.WitBroker).
GRANTS = frozenset(
    "artifacts.import-block artifacts.read artifacts.verify artifacts.commit "
    "artifacts.commit-json artifacts.static-report artifacts.publish approvals.request "
    "approvals.status model.generate-json mailbox.send mailbox.list mailbox.attachment "
    "mailbox.acknowledge agent-skills.list agent-skills.read agent-skills.run "
    "agent-skills.load packages.call".split()
)
# Lets a Wasm step load skills from the operator's catalog while it runs.
LOAD_GRANT = "agent-skills.load"
SKILL_GRANT = re.compile(r"skill\.[a-z]+(?:-[a-z]+)*\.[a-z]+(?:-[a-z]+)*")
WASM_ONLY = ("wit_skills", "agent_skills", "package_exports", "wasm_capabilities")
# Written by worker preparation and trusted by the runners.
RESERVED = ("sandbox", "mn_native_host_python")


def runner_name(options: dict[str, Any], runners: dict[str, str]) -> str | None:
    if isinstance(options.get("runner"), str):
        return options["runner"]
    module = options.get("runner_module")
    if module is None and "wasm_component" in options:
        return WASM
    return next((name for name, value in runners.items() if value == module), None)


def check_access(
    worker: str,
    options: dict[str, Any],
    dependencies: dict[str, Any],
    execution: dict[str, Any],
    schemas: SchemaBundle,
    report: VerificationReport,
    path: str,
) -> None:
    runner = runner_name(options, schemas.authoring["runners"])

    def add(severity: str, code: str, message: str, fix: str = "") -> None:
        report.add(severity, code, "access", f"Worker {worker}: {message}", path, fix=fix)

    for key in RESERVED:
        if key in options:
            add("error", "access.reserved", f"the runtime sets {key}", "Declare policy instead")
    if "policy" in options:
        _check_policy(options["policy"], runner, execution, schemas, add)
    if runner == WASM:
        _check_wasm(options, dependencies, add)
    else:
        for key in WASM_ONLY:
            if options.get(key):
                add("error", "access.wasm_only", f"{key} applies only to Wasm workers")


def _names(options: dict, key: str, add) -> list[str]:
    value = options.get(key, [])
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) for item in value)
        or len(set(value)) != len(value)
    ):
        add("error", "access.selection", f"{key} must be a list of distinct names")
        return []
    return value


def _check_wasm(options: dict[str, Any], dependencies: dict[str, Any], add) -> None:
    skills = dependencies.get("skills", [])
    declared = {"wit": set(), "agent_skill": set()}
    exports = {}
    for record in [*skills, *dependencies.get("packages", [])]:
        kind = "wit" if record.get("type") == "microservice" else record.get("type", "pip")
        if kind in declared:
            declared[kind].add(record["name"])
        elif "exports" in record:
            exports[record["name"]] = set(record["exports"])
    for name in _names(options, "wit_skills", add):
        if name not in declared["wit"]:
            add("error", "access.wit_skill", f"selects undeclared WIT skill {name}")
    public = _names(options, "agent_skills", add)
    for name in public:
        if name == "*":
            add(
                "warning",
                "access.all_skills",
                "may use every public skill, including ones added after installation",
                "Name the skills this step needs in agent_skills",
            )
        elif name not in declared["agent_skill"]:
            add("error", "access.agent_skill", f"selects undeclared public skill {name}")
    selected = options.get("package_exports", {})
    if not isinstance(selected, dict):
        add("error", "access.package_exports", "package_exports must map packages to exports")
        selected = {}
    for package, functions in selected.items():
        if package not in exports:
            add("error", "access.package_exports", f"{package} is not a dependency with exports")
        elif not isinstance(functions, list) or not set(map(str, functions)) <= exports[package]:
            add("error", "access.package_exports", f"{package} does not export every selection")
    grants = _names(options, "wasm_capabilities", add)
    for grant in grants:
        if grant not in GRANTS and not SKILL_GRANT.fullmatch(grant):
            add("error", "access.grant", f"unknown host grant {grant}")
    loads = LOAD_GRANT in grants
    if loads and dependencies.get("dynamic_skills", {}).get("enabled") is not True:
        add(
            "error",
            "access.dynamic_skills",
            f"{LOAD_GRANT} needs a blueprint that turns dynamic skills on",
            "Set dynamic_skills.enabled in dependencies.json, or remove the grant",
        )
    for prefix, present, key in (
        ("agent-skills.", public or loads, "agent_skills"),
        ("packages.", selected, "package_exports"),
    ):
        granted = any(grant.startswith(prefix) for grant in grants)
        if granted != bool(present):
            missing = key if granted else f"a {prefix}* grant in wasm_capabilities"
            add("warning", "access.unpaired", f"access has no effect without {missing}")


def _check_policy(policy, runner, execution, schemas, add) -> None:
    if runner == WASM:
        add(
            "error",
            "access.policy_runner",
            "a Wasm worker takes no sandbox policy",
            "Grant the calls it makes with wasm_capabilities or wit_skills",
        )
        return
    if runner not in {NATIVE, DOCKER}:
        add("error", "access.policy_runner", "only Native and Docker workers take a policy")
        return
    errors = schemas.errors(policy, "sandbox-policy")
    for error in errors:
        add(
            "error",
            "access.policy",
            f"policy{pointer(error.absolute_path)}: {schema_message(error)}",
        )
    if errors:
        return
    local = execution.get("runtime", {}).get("placement", {}).get("must_run_local") is True
    files = policy.get("filesystem", {})
    for rule in files.get("write", []):
        if rule.startswith("/") and rule.count("/") == 1:
            add("error", "access.policy_path", f"{rule} is a whole system directory")
    if any(rule.startswith("~/") for rules in files.values() for rule in rules) and not (
        local and runner == NATIVE
    ):
        add(
            "error",
            "access.policy_path",
            "only a Native worker pinned to this machine can open the home folder",
            "Set runtime.placement.must_run_local to true",
        )
    if "desktop" in policy and not (
        runner == NATIVE and local and execution.get("requirements", {}).get("os") == "darwin"
    ):
        add(
            "error",
            "access.desktop",
            "only a Native worker on this Mac can control the desktop",
            "Set requirements.os to darwin and runtime.placement.must_run_local to true",
        )
    network = policy.get("network", {})
    placement = execution.get("runtime", {}).get("placement", {})
    reachable = placement.get("mode") == "single_node" and not local
    own = {
        node.get("config", {}).get("microservice", {}).get("name")
        for key in ("nodes", "extra_nodes")
        for node in execution.get("agents", {}).get(key, [])
    }
    if own & set(network.get("microservices", [])) and (runner != NATIVE or not reachable):
        add(
            "error",
            "access.policy_microservice",
            "only a Native worker can call this blueprint's own microservice",
            "Use runtime.placement.mode single_node without must_run_local",
        )
    seen = set()
    for entry in network.get("hosts", []):
        host, key = entry["host"].lower(), (entry["host"].lower(), entry["port"])
        if key in seen:
            add("error", "access.policy_host", f"{host} is listed twice")
        seen.add(key)
        if _private_name(host):
            add(
                "error",
                "access.policy_host",
                f"{host} belongs to the node itself",
                "Declare a runtime service or a microservice",
            )
        if entry.get("access") == "read-only" and runner == NATIVE:
            add("error", "access.policy_host", "read-only host access needs the Docker runner")


def _private_name(host: str) -> bool:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        label = host.rpartition(".")[2]
        return label in {"localhost", "internal", "local"} or label.isdigit()
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
    )
