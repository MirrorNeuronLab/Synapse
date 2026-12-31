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


STEP_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]*$"


class AuthoringOptions(BaseModel):
    """What the user allows. Synapsy sets these; a model's own values are replaced."""

    model_config = ConfigDict(extra="forbid", strict=True)
    dynamic: bool | None = Field(
        default=None, description="Run-time graph changes: true requires, false forbids them."
    )
    auto_fix: bool | None = Field(
        default=None, description="Advisor-guided repair: true requires, false forbids it."
    )
    public_skills: list[str] = Field(
        default_factory=list, description="Whitelisted public Agent Skills the user allows."
    )


class ProblemBrief(BaseModel):
    """The model's structured reading of the problem, before any component is chosen."""

    model_config = ConfigDict(extra="forbid", strict=True)
    summary: str = Field(min_length=1)
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(min_length=1)
    constraints: list[str] = Field(default_factory=list)
    side_effects: list[str] = Field(default_factory=list)
    needs_model: bool
    needs_code: bool


class Selection(BaseModel):
    """One reused catalog component, named exactly as the catalog lists it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["agent", "motif", "skill", "block", "package", "public_skill", "blueprint"]
    id: str = Field(min_length=1)
    version: str = ""
    reason: str = Field(min_length=1)

    @property
    def reference(self) -> str:
        return f"{self.id}@{self.version}" if self.version and "@" not in self.id else self.id


class PolicyUse(BaseModel):
    """The policy that a handler step follows, and why it needs one."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    reason: str = Field(min_length=1)


class TopologyStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=STEP_ID, max_length=128)
    needs: list[str] = Field(default_factory=list)
    purpose: str = Field(min_length=1)
    implementation: Literal["block", "motif", "handler"]
    uses: str | None = None
    public_skills: list[str] = Field(default_factory=list)
    policy: PolicyUse | None = None


class MotifUse(BaseModel):
    """A selected workflow motif and the topology step bound to each of its slots."""

    model_config = ConfigDict(extra="forbid", strict=True)
    uses: str
    slots: dict[str, str]


class StepTemplate(BaseModel):
    """A step that is not in the fixed graph but may be started during a run."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=STEP_ID, max_length=128)
    purpose: str = Field(min_length=1)


class DynamicRegion(BaseModel):
    """Where a controller step may change the graph, and with which templates."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=STEP_ID, max_length=128)
    strategy: Literal["replace_path", "checkpoint_fanout"]
    controller: str
    exit: str | None = None
    templates: list[str] = Field(min_length=1)


class Dynamics(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1)
    templates: list[StepTemplate] = Field(min_length=1)
    regions: list[DynamicRegion] = Field(min_length=1)


class AutoFix(BaseModel):
    """Bounded repair of steps that fail after their own retries."""

    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1)
    actions: list[Literal["retry", "retry_with_hint", "substitute", "replan", "skip", "abort"]] = (
        Field(min_length=1)
    )
    steps: list[str] = Field(default_factory=list)
    templates: list[StepTemplate] = Field(default_factory=list)


class Topology(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    steps: list[TopologyStep] = Field(min_length=1)
    motifs: list[MotifUse] = Field(default_factory=list)
    dynamic: Dynamics | None = None
    auto_fix: AutoFix | None = None


class Proposal(BaseModel):
    """What every reviewable draft carries: identity, options, components and steps."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$", max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    tagline: str | None = Field(default=None, min_length=1, max_length=80)
    options: AuthoringOptions = Field(default_factory=AuthoringOptions)
    selections: list[Selection] = Field(default_factory=list)
    topology: Topology

    @property
    def constraints(self) -> dict[str, str]:
        return {
            key: value
            for key, value in {"id": self.id, "name": self.name, "tagline": self.tagline}.items()
            if value is not None
        }


class CompositionDraft(Proposal):
    """Reviewable stages 1-3: the problem, the reused components and the topology.

    A model fills a draft into a complete BlueprintPlan; the draft itself writes no files.
    """

    draft_version: Literal["synapsy.draft.v1"] = "synapsy.draft.v1"
    brief: str = Field(min_length=1)
    problem: ProblemBrief
    selections: list[Selection] = Field(min_length=1)


class FileChange(BaseModel):
    """One package file the update will touch, and why."""

    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1)
    action: Literal["add", "change", "delete"]
    reason: str = Field(min_length=1)


class UpdateDraft(Proposal):
    """The reviewable first stage of an update: what changes in an existing blueprint.

    ``topology`` is the complete workflow after the update and ``selections`` names only the
    components the update adds. A step may disappear only when ``removed_steps`` names it.
    """

    draft_version: Literal["synapsy.update-draft.v1"] = "synapsy.update-draft.v1"
    request: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    keep: list[str] = Field(
        default_factory=list, description="Existing behavior the update must not change."
    )
    limitations: list[str] = Field(
        default_factory=list, description="Limits, and anything the components cannot support."
    )
    side_effects: list[str] = Field(
        default_factory=list, description="New actions outside the workflow."
    )
    removed_steps: list[str] = Field(default_factory=list)
    files: list[FileChange] = Field(min_length=1)
    improves_policy: bool = Field(
        default=False, description="Set by Synapsy for an update from evidence; leave it out."
    )
    read: list[str] = Field(
        default_factory=list, description="Other text files to read before editing."
    )


class TextEdit(BaseModel):
    """Replace one passage that occurs exactly once in a file."""

    model_config = ConfigDict(extra="forbid", strict=True)
    old: str = Field(min_length=1)
    new: str


class JsonEdit(BaseModel):
    """One RFC 6902 operation on a JSON document; "-" appends to an array."""

    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["add", "replace", "remove"]
    path: str = Field(description="JSON pointer, such as /steps/0/goal.")
    value: Any = None


class BlueprintChange(BaseModel):
    """Edits to an existing blueprint, by package path. Files it does not name stay as they are."""

    model_config = ConfigDict(extra="forbid", strict=True)
    change_version: Literal["synapsy.change.v1"] = "synapsy.change.v1"
    base: str | None = Field(
        default=None, description="Set by Synapsy: the blueprint version these edits apply to."
    )
    summary: str = Field(min_length=1)
    documents: dict[str, list[JsonEdit]] = Field(
        default_factory=dict, description="JSON files to edit in place, by path."
    )
    edits: dict[str, list[TextEdit]] = Field(
        default_factory=dict, description="Text files to edit in place, by path."
    )
    files: dict[str, str] = Field(
        default_factory=dict, description="New or completely rewritten text files, by path."
    )
    delete: list[str] = Field(default_factory=list)
