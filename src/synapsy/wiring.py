"""Dependencies that block default implementations need, as one declarative table.

The SDK enforces these rules in code (``mn_sdk/blueprints/block_requirements.py``)
and its public block catalog does not yet publish them as data. This table is the
single place Synapsy records them; verification and both planner stages read it.
SDK components are named by component (``web-ui``) and resolved to their
distribution through the selected catalog, so a renamed distribution needs no edit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .catalog import Catalog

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

    def name(self, catalog: Catalog) -> str:
        return self.skill or component_distribution(catalog, self.component)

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


def component_distribution(catalog: Catalog, component: str) -> str:
    """The distribution of an SDK component in the selected catalog."""
    for entry in catalog.of_kind("package"):
        if entry.metadata.get("component") == component:
            return entry.distribution or entry.id
    return f"<SDK component {component} is not in the selected catalog>"


def block_family(uses: str) -> str:
    return uses.rsplit(".", 1)[-1].split("@")[0]


def requirements_for(
    uses: str, config: dict[str, Any], adapters: dict[str, Any]
) -> list[DefaultRequirement]:
    family = block_family(uses)
    return [item for item in REQUIREMENTS if item.applies(family, config, adapters)]


def describe(uses: str, catalog: Catalog) -> list[dict[str, str]]:
    """Planner-facing summary of a block's default-implementation dependencies."""
    family = block_family(uses)
    result = [
        {
            "field": "packages",
            "name": component_distribution(catalog, BLOCKS_COMPONENT),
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
        result.append(
            {"field": item.field, "name": item.name(catalog), "when": when, "reason": item.reason}
        )
    return result
