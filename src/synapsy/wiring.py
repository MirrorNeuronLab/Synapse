"""Dependencies that block default implementations need, as one declarative table.

The SDK enforces these rules in code (``mn_sdk/blueprints/block_requirements.py``)
and its public block catalog does not yet publish them as data. This table is the
single place Synapsy records them; verification and both planner stages read it.
SDK components are named by component (``web-ui``). A blueprint selects them with the
extras of the single ``mn-sdk`` package; earlier blueprints declared one distribution
per component, which verification still recognizes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .catalog import LEGACY_SDK_PACKAGE, SDK_PACKAGE, Catalog

# The SDK component that provides every mn.blocks implementation.
BLOCKS_COMPONENT = "blueprint-blocks"


@dataclass(frozen=True)
class DefaultRequirement:
    family: str
    # The capability adapter that replaces the default implementation.
    unless_adapter: str
    field: Literal["skills", "packages"]
    reason: str
    skill: str = ""
    component: str = ""
    # Report artifact formats that select the default; empty means always.
    formats: frozenset[str] = frozenset()

    @property
    def name(self) -> str:
        return self.skill or component_label(self.component)

    def applies(self, family: str, config: dict[str, Any], adapters: dict[str, Any]) -> bool:
        if family != self.family or self.unless_adapter in adapters:
            return False
        if not self.formats:
            return True
        artifacts = config.get("artifacts", [])
        return any(
            isinstance(item, dict) and item.get("format") in self.formats for item in artifacts
        )


REQUIREMENTS = (
    DefaultRequirement(
        "evidence_intake",
        "read_source",
        "skills",
        "The default evidence reader converts source documents to Markdown",
        skill="mirrorneuron-docs-to-markdown-skill",
    ),
    DefaultRequirement(
        "report_publication",
        "publish",
        "skills",
        "Default Markdown and HTML report publication renders through the web report skill",
        skill="mirrorneuron-web-report-skill",
        formats=frozenset({"markdown", "html"}),
    ),
    DefaultRequirement(
        "report_publication",
        "publish",
        "packages",
        "Static web_ui report handles need the SDK web-ui component",
        component="web-ui",
        formats=frozenset({"web_ui"}),
    ),
)


def component_label(component: str) -> str:
    return f"{SDK_PACKAGE}[{component}]"


def declared_components(packages: list[dict[str, Any]], catalog: Catalog) -> set[str]:
    """SDK components a blueprint's ``dependencies.packages`` selects."""
    selected = set()
    for record in packages:
        if record.get("name") == SDK_PACKAGE:
            selected.update(record.get("extras", []))
            continue
        entry = catalog.find("package", str(record.get("name", "")))
        if entry and entry.metadata.get("component"):
            selected.add(entry.metadata["component"])
    return selected


def companion_modules(packages: list[dict[str, Any]], catalog: Catalog) -> set[str]:
    """SDK modules a payload may import beside ``mn_sdk.blueprint``."""
    modules = set()
    for record in packages:
        entry = catalog.find("package", str(record.get("name", "")))
        if entry is None:
            continue
        if entry.id == SDK_PACKAGE:
            known = entry.metadata.get("components", {})
            modules.add("mn_sdk.common")
            modules.update(known[name] for name in record.get("extras", []) if name in known)
        elif entry.metadata.get("module"):
            modules.add(entry.metadata["module"])
    return modules


def declares_sdk(packages: list[dict[str, Any]]) -> bool:
    return any(item.get("name") in {SDK_PACKAGE, LEGACY_SDK_PACKAGE} for item in packages)


def block_family(uses: str) -> str:
    return uses.rsplit(".", 1)[-1].split("@")[0]


def requirements_for(
    uses: str, config: dict[str, Any], adapters: dict[str, Any]
) -> list[DefaultRequirement]:
    family = block_family(uses)
    return [item for item in REQUIREMENTS if item.applies(family, config, adapters)]


def describe(uses: str) -> list[dict[str, str]]:
    """Planner-facing summary of a block's default-implementation dependencies."""
    family = block_family(uses)
    result = [
        {
            "field": "packages",
            "name": component_label(BLOCKS_COMPONENT),
            "when": "always",
            "reason": "Provides every mn.blocks implementation",
        }
    ]
    for item in REQUIREMENTS:
        if item.family != family:
            continue
        when = f"unless an adapters.{item.unless_adapter} capability adapter is supplied"
        if item.formats:
            when += "; for report artifacts with format " + " or ".join(sorted(item.formats))
        result.append({"field": item.field, "name": item.name, "when": when, "reason": item.reason})
    return result
