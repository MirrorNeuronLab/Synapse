"""Public, JSON-serializable authoring and diagnostic contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class Finding:
    severity: Literal["error", "warning", "info"]
    code: str
    category: str
    message: str
    path: str = ""
    pointer: str = ""
    fix: str = ""
    line: int | None = None


@dataclass
class VerificationReport:
    blueprint: str
    schema_source: str
    findings: list[Finding] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)

    def add(
        self,
        severity: str,
        code: str,
        category: str,
        message: str,
        path: str = "",
        pointer: str = "",
        fix: str = "",
        line: int | None = None,
    ) -> None:
        self.findings.append(Finding(severity, code, category, message, path, pointer, fix, line))

    @property
    def valid(self) -> bool:
        return not any(item.severity == "error" for item in self.findings)

    def passes(self, strict: bool = False) -> bool:
        return self.valid and not (
            strict and any(item.severity == "warning" for item in self.findings)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_version": "synapsy.verify.v1",
            "valid": self.valid,
            "summary": {
                level: sum(item.severity == level for item in self.findings)
                for level in ("error", "warning", "info")
            },
            **asdict(self),
        }


class ExtensionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    required: bool = True
    document: dict[str, Any]
    file: str | None = None


class BlueprintPlan(BaseModel):
    """LLMs propose this data; the assembler owns paths, schemas and validation."""

    model_config = ConfigDict(extra="forbid", strict=True)
    plan_version: Literal["synapsy.plan.v1"] = "synapsy.plan.v1"
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=128)
    name: str = Field(min_length=1, max_length=200)
    tagline: str = Field(min_length=1, max_length=80)
    version: str = "1.0.0"
    payload_api: Literal["mn.blueprint.v1"] | None = "mn.blueprint.v1"
    license: str | None = None
    terms: str | None = None
    document_paths: dict[
        Literal["workflow", "execution", "contracts", "config", "dependencies"], str
    ] = Field(default_factory=dict)
    description: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    references: list[str] = Field(default_factory=list)
    workflow: dict[str, Any]
    execution: dict[str, Any]
    contracts: dict[str, Any]
    config: dict[str, Any] = Field(default_factory=dict)
    dependencies: dict[str, Any] = Field(default_factory=dict)
    extensions: dict[str, ExtensionPlan] = Field(default_factory=dict)
    files: dict[str, str] = Field(default_factory=dict)
    sandbox: str = ""
    acceptance: list[str] = Field(default_factory=list)
