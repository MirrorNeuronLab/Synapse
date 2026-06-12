"""Scaffold runnable MirrorNeuron blueprint folders from Synapse plans."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .catalog import find_workspace_root
from .models import CompositionPlan
from .render import plan_to_markdown
from .validate import validate_blueprint_plan


def scaffold_blueprint(
    plan: CompositionPlan | dict[str, object],
    *,
    workspace_root: str | Path | None = None,
    output_root: str | Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create a blueprint folder with manifest, config, docs, inputs, and a mock runner."""

    normalized = plan if isinstance(plan, CompositionPlan) else CompositionPlan.from_dict(plan)
    root = find_workspace_root(workspace_root)
    blueprint_root = Path(output_root).expanduser().resolve() if output_root else root / "mn-blueprints"
    blueprint_dir = blueprint_root / normalized.blueprint_id
    if blueprint_dir.exists() and not overwrite:
        raise FileExistsError(f"Blueprint already exists: {blueprint_dir}")
    if blueprint_dir.exists() and overwrite:
        shutil.rmtree(blueprint_dir)

    validation = validate_blueprint_plan(normalized, workspace_root=root)
    if not validation.valid:
        raise ValueError(f"Cannot scaffold invalid plan: {validation.errors}")

    _write_blueprint(normalized, blueprint_dir)
    return {
        "blueprint_id": normalized.blueprint_id,
        "blueprint_dir": str(blueprint_dir),
        "manifest": str(blueprint_dir / "manifest.json"),
        "config": str(blueprint_dir / "config" / "default.json"),
        "runner": str(blueprint_dir / "payloads" / "network_monitor" / "scripts" / "run_blueprint.py"),
        "quick_test": (
            "python3.11 payloads/network_monitor/scripts/run_blueprint.py "
            "--events inputs/sample_network_events.jsonl --runs-root /tmp/mirror-neuron-runs"
        ),
        "validation": validation.to_dict(),
    }


def _write_blueprint(plan: CompositionPlan, blueprint_dir: Path) -> None:
    (blueprint_dir / "config").mkdir(parents=True, exist_ok=True)
    (blueprint_dir / "inputs").mkdir(parents=True, exist_ok=True)
    (blueprint_dir / "outputs").mkdir(parents=True, exist_ok=True)
    (blueprint_dir / "payloads" / "network_monitor" / "scripts").mkdir(parents=True, exist_ok=True)
    (blueprint_dir / "tests").mkdir(parents=True, exist_ok=True)

    _write_json(blueprint_dir / "manifest.json", _manifest(plan))
    _write_json(blueprint_dir / "config" / "default.json", _config(plan))
    _write_json(blueprint_dir / "config" / "overwrite.json", {})
    (blueprint_dir / "README.md").write_text(_readme(plan), encoding="utf-8")
    (blueprint_dir / "SPEC.md").write_text(_spec(plan), encoding="utf-8")
    (blueprint_dir / "payloads" / "network_monitor" / "README.md").write_text(
        "Network monitoring mock runner payload for the generated Synapse blueprint.\n",
        encoding="utf-8",
    )
    (blueprint_dir / "payloads" / "network_monitor" / "scripts" / "run_blueprint.py").write_text(
        RUNNER_SOURCE,
        encoding="utf-8",
    )
    (blueprint_dir / "inputs" / "sample_network_events.jsonl").write_text(SAMPLE_EVENTS, encoding="utf-8")
    (blueprint_dir / "outputs" / ".gitkeep").write_text("", encoding="utf-8")
    (blueprint_dir / "tests" / "test_network_monitor.py").write_text(TEST_SOURCE, encoding="utf-8")
    (blueprint_dir / "composition_plan.md").write_text(plan_to_markdown(plan), encoding="utf-8")
    _write_json(blueprint_dir / "composition_plan.json", plan.to_dict())


def _manifest(plan: CompositionPlan) -> dict[str, Any]:
    selected_nodes = [
        {"node_id": "ingress", "uses": "mn-agents.control_router@1.0.0"},
        {"node_id": "network_monitor", "uses": "mn-agents.data_python_executor@1.0.0"},
        {"node_id": "approval_gate", "uses": "mn-agents.control_approval_gate@1.0.0"},
        {"node_id": "alert_sink", "uses": "mn-agents.control_join@1.0.0"},
    ]
    return {
        "manifest_version": "1.0",
        "name": plan.title,
        "description": plan.problem_summary,
        "graph_id": f"{plan.blueprint_id}_v1",
        "job_name": plan.blueprint_id.replace("_", "-"),
        "entrypoints": ["ingress"],
        "initial_inputs": {
            "ingress": [
                {
                    "scenario": "sample_network_monitoring",
                    "events": "inputs/sample_network_events.jsonl",
                    "mode": "dry_run",
                }
            ]
        },
        "edges": [
            {
                "edge_id": "ingress_to_monitor",
                "from_node": "ingress",
                "message_type": "network_events",
                "to_node": "network_monitor",
            },
            {
                "edge_id": "monitor_to_approval",
                "from_node": "network_monitor",
                "message_type": "security_alarm",
                "to_node": "approval_gate",
            },
            {
                "edge_id": "approval_to_alert_sink",
                "from_node": "approval_gate",
                "message_type": "approved_security_alarm",
                "to_node": "alert_sink",
            },
        ],
        "metadata": {
            "blueprint_id": plan.blueprint_id,
            "name": plan.title,
            "description": plan.problem_summary,
            "category": plan.category,
            "generated_by": "Synapse mn-orchastrator",
            "reference_blueprints": list(plan.reference_blueprints),
            "selected_skills": [skill.to_dict() for skill in plan.selected_skills],
            "agent_templates": {
                "library": "../mn-agents/index.json",
                "nodes": selected_nodes,
                "renderer": "mn_blueprint_support.render_manifest_agent_templates",
                "render_tool": "../mn-agents/tools/render_agent_templates.py",
                "rendered_output": "manifest.rendered.json or runtime metadata",
            },
            "configuration_contract": {
                "required_files": [
                    "manifest.json",
                    "README.md",
                    "SPEC.md",
                    "config/default.json",
                    "payloads/",
                ],
                "optional_files": ["config/overwrite.json"],
            },
            "quick_test": {
                "enabled": True,
                "command": "python3.11 payloads/network_monitor/scripts/run_blueprint.py --events inputs/sample_network_events.jsonl --runs-root /tmp/mirror-neuron-runs",
            },
            "runtime_features": [
                "network event normalization",
                "deterministic suspicious-behavior scoring",
                "dry-run alarm generation",
                "human approval gate before response actions",
                "local run-store artifacts",
            ],
            "safety": {
                "default_mode": "dry_run",
                "destructive_actions": "not executed by this blueprint",
                "operator_review": "required before blocking, isolating, or changing firewall policy",
            },
            "output_contract": {
                "stdout": "JSON object with alarm, risk, events, artifact paths, and run metadata",
                "result_json": "result.json",
                "final_artifact_json": "final_artifact.json",
                "events_jsonl": "events.jsonl",
                "local_run_store": "~/.mn/runs/<run_id>/ or --runs-root/<run_id>/",
            },
        },
        "nodes": [
            {
                "node_id": "ingress",
                "role": "network_event_ingress",
                "type": "map",
                "agent_type": "router",
                "uses": "mn-agents.control_router@1.0.0",
                "with": {
                    "role": "network_event_ingress",
                    "node_type": "map",
                    "emit_type": "network_events",
                },
                "config": {
                    "emit_type": "network_events",
                    "input_path": "inputs/sample_network_events.jsonl",
                },
            },
            {
                "node_id": "network_monitor",
                "role": "network_security_monitor",
                "type": "generic",
                "agent_type": "executor",
                "uses": "mn-agents.data_python_executor@1.0.0",
                "with": {
                    "role": "network_security_monitor",
                    "node_type": "generic",
                    "script": "scripts/run_blueprint.py",
                    "upload_path": "network_monitor",
                    "output_message_type": "security_alarm",
                },
                "config": {
                    "command": ["python3.11", "scripts/run_blueprint.py"],
                    "upload_path": "network_monitor",
                    "upload_as": "network_monitor",
                    "workdir": "/sandbox/job/network_monitor",
                    "output_message_type": "security_alarm",
                    "pool": "default",
                    "pool_slots": 1,
                    "environment": {
                        "MN_BLUEPRINT_ID": plan.blueprint_id,
                        "MN_RUN_MODE": "dry_run",
                    },
                },
            },
            {
                "node_id": "approval_gate",
                "role": "human_review_gate",
                "type": "map",
                "agent_type": "router",
                "uses": "mn-agents.control_approval_gate@1.0.0",
                "with": {
                    "role": "human_review_gate",
                    "node_type": "map",
                    "approval_required": True,
                },
                "config": {
                    "approval_required": True,
                    "default_decision": "dry_run_alert_only",
                    "blocked_actions": ["isolate_host", "block_domain", "change_firewall_policy"],
                },
            },
            {
                "node_id": "alert_sink",
                "role": "alert_artifact_sink",
                "type": "reduce",
                "agent_type": "aggregator",
                "uses": "mn-agents.control_join@1.0.0",
                "with": {
                    "role": "alert_artifact_sink",
                    "node_type": "reduce",
                    "complete_on_message": True,
                    "terminal_sink": True,
                    "complete_run": True,
                },
                "config": {
                    "complete_on_message": True,
                    "terminal_sink": True,
                    "complete_run": True,
                },
            },
        ],
        "policies": {"recovery_mode": "local_restart"},
        "requiredContextEngine": False,
    }


def _config(plan: CompositionPlan) -> dict[str, Any]:
    return {
        "standard_version": "1.0",
        "identity": {
            "blueprint_id": plan.blueprint_id,
            "name": plan.title,
        },
        "mode": "dry_run",
        "metadata": {
            "category": plan.category,
            "reference_blueprints": list(plan.reference_blueprints),
            "generated_by": "Synapse mn-orchastrator",
        },
        "inputs": {
            "adapter": "file",
            "description": "JSONL network flow, DNS, auth, and endpoint events.",
            "path": "inputs/sample_network_events.jsonl",
            "payload": {},
        },
        "network_monitor": {
            "risk_thresholds": {
                "low": 0,
                "medium": 25,
                "high": 60,
                "critical": 90,
            },
            "signal_weights": {
                "port_scan": 30,
                "suspicious_remote_port": 20,
                "large_outbound_transfer": 25,
                "suspicious_dns": 30,
                "known_malware_label": 45,
                "failed_login_burst": 20,
                "admin_protocol_exposed": 25,
            },
            "alert_policy": {
                "medium": ["notify_operator"],
                "high": ["notify_operator", "open_investigation"],
                "critical": ["notify_operator", "open_incident", "require_human_approval"],
            },
            "require_human_approval_for": [
                "isolate_host",
                "block_domain",
                "change_firewall_policy",
                "disable_account",
            ],
        },
        "output_skills": {
            "email_alarm": {
                "enabled": False,
                "skill": "email-delivery-skill",
                "mode": "dry_run",
                "description": "Enable only after configuring approved recipient and delivery credentials.",
            }
        },
        "outputs": {
            "adapter": "local_run_store",
            "run_root": "~/.mn/runs",
            "artifacts": ["run.json", "config.json", "inputs.json", "events.jsonl", "result.json", "final_artifact.json"],
        },
        "privacy": {
            "redact_payloads": True,
            "store_packet_payload_samples": False,
        },
        "budgets": {
            "max_runtime_seconds": 300,
            "max_events": 10000,
            "max_disk_mb": 100,
        },
    }


def _readme(plan: CompositionPlan) -> str:
    return f"""# {plan.title}

`Blueprint ID:` `{plan.blueprint_id}`

This generated blueprint monitors network events, scores suspicious spamware/malware/hack behavior, and writes a dry-run alarm artifact for human review.

## How To Run

```bash
cd mn-blueprints/{plan.blueprint_id}
python3.11 payloads/network_monitor/scripts/run_blueprint.py \\
  --events inputs/sample_network_events.jsonl \\
  --runs-root /tmp/mirror-neuron-runs
```

The runner writes `run.json`, `config.json`, `inputs.json`, `events.jsonl`, `result.json`, and `final_artifact.json` under the selected run root.

## Safety

This blueprint does not block traffic, isolate hosts, change firewall policy, or disable accounts. It produces decision-support artifacts and requires human approval before any real response action.

## Reference Blueprints

{_markdown_list(plan.reference_blueprints)}

## Selected Agents

{_markdown_list(selection.template_id for selection in plan.selected_agents)}

## Selected Skills

{_markdown_list(selection.skill_id for selection in plan.selected_skills)}
"""


def _spec(plan: CompositionPlan) -> str:
    return f"""# {plan.title} SPEC

## Goal

{plan.problem_summary}

## Customer Problem

Network telemetry, DNS events, endpoint labels, and authentication events are noisy. Operators need a small workflow that highlights suspicious behavior, explains which signals fired, and produces an alarm artifact without taking irreversible action.

## Inputs

- JSONL network flow events
- DNS events
- endpoint detection labels
- login or authentication events

## Output

The blueprint emits a security alarm artifact with risk level, risk score, triggered signals, source event IDs, and recommended next steps.

## Evaluation Criteria

- Suspicious sample events produce a high or critical alarm.
- Benign events do not trigger destructive recommendations.
- Every alarm traces back to source event IDs.
- Response actions remain dry-run unless explicitly approved outside the blueprint.

## Prototype Limits

The bundled runner is a deterministic mock implementation. It is suitable for local validation and blueprint review, not production packet capture or SIEM replacement.
"""


def _markdown_list(items: Any) -> str:
    values = list(items)
    if not values:
        return "- None"
    return "\n".join(f"- `{item}`" for item in values)


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


SAMPLE_EVENTS = """\
{"event_id":"evt_001","timestamp":"2026-05-15T12:00:00Z","event_type":"flow","src_ip":"10.0.1.24","dst_ip":"203.0.113.44","dst_port":4444,"protocol":"tcp","bytes_out":8240000,"bytes_in":12000,"process":"unknown.exe"}
{"event_id":"evt_002","timestamp":"2026-05-15T12:00:05Z","event_type":"dns","src_ip":"10.0.1.24","query":"xj92-kla8-qwe7-malware-control.example.bad","answer":"203.0.113.44"}
{"event_id":"evt_003","timestamp":"2026-05-15T12:00:12Z","event_type":"auth","src_ip":"10.0.1.24","user":"svc-backup","failed_attempts":18,"success":false}
{"event_id":"evt_004","timestamp":"2026-05-15T12:01:00Z","event_type":"endpoint_alert","src_ip":"10.0.1.24","label":"suspected malware beacon","severity":"high"}
"""


RUNNER_SOURCE = r'''#!/usr/bin/env python3.11
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


BLUEPRINT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_EVENTS = BLUEPRINT_DIR / "inputs" / "sample_network_events.jsonl"
DEFAULT_CONFIG = BLUEPRINT_DIR / "config" / "default.json"


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"event line must be an object: {line}")
            events.append(value)
    return events


def score_events(events: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
    monitor = config.get("network_monitor", {})
    weights = monitor.get("signal_weights", {})
    signals: list[dict[str, Any]] = []
    unique_ports_by_src: dict[str, set[int]] = {}

    for event in events:
        event_id = str(event.get("event_id", "unknown"))
        event_type = str(event.get("event_type", "")).lower()
        src_ip = str(event.get("src_ip", "unknown"))
        dst_port = int(event.get("dst_port", 0) or 0)
        if dst_port:
            unique_ports_by_src.setdefault(src_ip, set()).add(dst_port)

        if dst_port in {23, 135, 139, 445, 3389, 4444, 5555, 6667}:
            signals.append(_signal("suspicious_remote_port", event_id, weights, f"remote port {dst_port} is commonly abused"))
        if dst_port in {22, 3389, 5900} and event.get("direction") == "inbound":
            signals.append(_signal("admin_protocol_exposed", event_id, weights, f"admin protocol exposed on port {dst_port}"))
        if int(event.get("bytes_out", 0) or 0) >= 5_000_000:
            signals.append(_signal("large_outbound_transfer", event_id, weights, "large outbound transfer from monitored host"))
        if event_type == "dns" and _suspicious_domain(str(event.get("query", ""))):
            signals.append(_signal("suspicious_dns", event_id, weights, "DNS query resembles malware or command-and-control traffic"))
        label = " ".join(str(event.get(key, "")) for key in ("label", "threat_label", "process")).lower()
        if any(word in label for word in ("malware", "beacon", "trojan", "spamware", "ransom")):
            signals.append(_signal("known_malware_label", event_id, weights, "endpoint or process label indicates possible malware"))
        if event_type == "auth" and int(event.get("failed_attempts", 0) or 0) >= 10:
            signals.append(_signal("failed_login_burst", event_id, weights, "many failed login attempts observed"))

    for src_ip, ports in unique_ports_by_src.items():
        if len(ports) >= 8:
            signals.append(
                {
                    "signal": "port_scan",
                    "event_id": f"src:{src_ip}",
                    "score": int(weights.get("port_scan", 30)),
                    "reason": f"{src_ip} touched {len(ports)} distinct destination ports",
                }
            )

    risk_score = sum(item["score"] for item in signals)
    thresholds = monitor.get("risk_thresholds", {})
    risk_level = "LOW"
    if risk_score >= int(thresholds.get("critical", 90)):
        risk_level = "CRITICAL"
    elif risk_score >= int(thresholds.get("high", 60)):
        risk_level = "HIGH"
    elif risk_score >= int(thresholds.get("medium", 25)):
        risk_level = "MEDIUM"
    return {
        "risk_score": risk_score,
        "risk_level": risk_level,
        "signals": signals,
        "source_event_ids": sorted({item["event_id"] for item in signals}),
    }


def _signal(name: str, event_id: str, weights: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "signal": name,
        "event_id": event_id,
        "score": int(weights.get(name, 0)),
        "reason": reason,
    }


def _suspicious_domain(domain: str) -> bool:
    value = domain.lower()
    if any(word in value for word in ("malware", "beacon", "botnet", "spam", "phish", "control")):
        return True
    labels = value.split(".")
    return any(len(label) > 24 or label.count("-") >= 3 for label in labels)


def build_alarm(events: list[dict[str, Any]], risk: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    policy = config.get("network_monitor", {}).get("alert_policy", {})
    risk_level = str(risk["risk_level"]).lower()
    actions = list(policy.get(risk_level, ["log_only"]))
    if risk["risk_level"] in {"HIGH", "CRITICAL"}:
        alarm_status = "ALARM"
    elif risk["risk_level"] == "MEDIUM":
        alarm_status = "WATCH"
    else:
        alarm_status = "OK"
    return {
        "schema_version": "mn.security.network_alarm.v1",
        "alarm_status": alarm_status,
        "risk_level": risk["risk_level"],
        "risk_score": risk["risk_score"],
        "recommended_actions": actions,
        "requires_human_approval_before_response": True,
        "dry_run": True,
        "event_count": len(events),
        "source_event_ids": risk["source_event_ids"],
        "signals": risk["signals"],
        "operator_message": _operator_message(alarm_status, risk),
    }


def _operator_message(alarm_status: str, risk: dict[str, Any]) -> str:
    if alarm_status == "ALARM":
        return "Suspicious network behavior detected. Review source events before blocking, isolating, or changing policy."
    if alarm_status == "WATCH":
        return "Potentially suspicious behavior detected. Continue monitoring and review the triggered signals."
    return "No actionable suspicious behavior detected in the provided sample."


def write_run_store(run_dir: Path, config: dict[str, Any], events: list[dict[str, Any]], alarm: dict[str, Any]) -> dict[str, str]:
    run_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    result = {
        "blueprint": config["identity"]["blueprint_id"],
        "status": "completed",
        "alarm": alarm,
        "generated_at": now,
    }
    artifacts = {
        "run": run_dir / "run.json",
        "config": run_dir / "config.json",
        "inputs": run_dir / "inputs.json",
        "events": run_dir / "events.jsonl",
        "result": run_dir / "result.json",
        "final_artifact": run_dir / "final_artifact.json",
    }
    artifacts["run"].write_text(json.dumps({"run_id": run_dir.name, "status": "completed", "updated_at": now}, indent=2) + "\n", encoding="utf-8")
    artifacts["config"].write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    artifacts["inputs"].write_text(json.dumps({"events": events}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    artifacts["events"].write_text("\n".join(json.dumps({"type": "source_event", "event": event}, sort_keys=True) for event in events) + "\n", encoding="utf-8")
    artifacts["result"].write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    artifacts["final_artifact"].write_text(json.dumps(alarm, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {name: str(path) for name, path in artifacts.items()}


def run_blueprint(
    *,
    events_path: str | Path = DEFAULT_EVENTS,
    config_path: str | Path = DEFAULT_CONFIG,
    runs_root: str | Path | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    config = load_json(Path(config_path))
    events = load_events(Path(events_path))
    risk = score_events(events, config)
    alarm = build_alarm(events, risk, config)
    run_root = Path(runs_root or os.path.expanduser(config.get("outputs", {}).get("run_root", "~/.mn/runs"))).expanduser()
    final_run_id = run_id or f"{config['identity']['blueprint_id']}-mock"
    artifacts = write_run_store(run_root / final_run_id, config, events, alarm)
    return {
        "blueprint": config["identity"]["blueprint_id"],
        "run_id": final_run_id,
        "risk": risk,
        "alarm": alarm,
        "artifacts": artifacts,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the generated network monitoring blueprint.")
    parser.add_argument("--events", default=str(DEFAULT_EVENTS), help="Path to JSONL network events.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Path to config/default.json.")
    parser.add_argument("--runs-root", default=None, help="Run-store root. Defaults to config outputs.run_root.")
    parser.add_argument("--run-id", default=None, help="Optional deterministic run id.")
    parser.add_argument("--compact", action="store_true", help="Print compact JSON.")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    result = run_blueprint(
        events_path=args.events,
        config_path=args.config,
        runs_root=args.runs_root,
        run_id=args.run_id,
    )
    print(json.dumps(result, indent=None if args.compact else 2, sort_keys=True))


if __name__ == "__main__":
    main()
'''


TEST_SOURCE = r'''from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


BLUEPRINT_DIR = Path(__file__).resolve().parents[1]
RUNNER = BLUEPRINT_DIR / "payloads" / "network_monitor" / "scripts" / "run_blueprint.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("generated_network_monitor_runner", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_sample_network_events_trigger_alarm(tmp_path: Path) -> None:
    runner = _load_runner()
    result = runner.run_blueprint(
        events_path=BLUEPRINT_DIR / "inputs" / "sample_network_events.jsonl",
        config_path=BLUEPRINT_DIR / "config" / "default.json",
        runs_root=tmp_path,
        run_id="test-run",
    )

    assert result["alarm"]["alarm_status"] == "ALARM"
    assert result["alarm"]["risk_level"] in {"HIGH", "CRITICAL"}
    assert result["alarm"]["requires_human_approval_before_response"] is True
    assert Path(result["artifacts"]["final_artifact"]).exists()
'''
