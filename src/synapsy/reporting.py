from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.tree import Tree

from .models import VerificationReport


def markdown_report(report: VerificationReport) -> str:
    def cell(value) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    status = "PASS" if report.valid else "FAIL"
    counts = report.to_dict()["summary"]
    lines = [
        f"# Blueprint verification: {status}",
        "",
        f"Blueprint: `{report.blueprint}`",
        "",
        f"Schema source: {report.schema_source}",
        "",
        f"{counts['error']} errors · {counts['warning']} warnings · {counts['info']} notes",
        "",
        "## Checks",
        "",
        "| Check | Result |",
        "| --- | --- |",
    ]
    lines.extend(f"| {cell(key)} | {cell(value)} |" for key, value in report.checks.items())
    lines.extend(["", "## Metrics", "", "| Metric | Value |", "| --- | --- |"])
    lines.extend(f"| {cell(key)} | {cell(value)} |" for key, value in report.metrics.items())
    lines.extend(["", "## Findings", ""])
    for finding in report.findings:
        location = finding.path + finding.pointer + (f":{finding.line}" if finding.line else "")
        lines.extend(
            [
                f"### {finding.severity.upper()} `{finding.code}`",
                "",
                f"Location: `{location or 'package'}`",
                "",
                finding.message,
                "",
            ]
        )
        if finding.fix:
            lines.extend(["Fix: " + finding.fix, ""])
    if not report.findings:
        lines.extend(["No findings in completed checks.", ""])
    lines.extend(["## File layout", "", "```text", *report.files, "```", ""])
    return "\n".join(lines)


def render_report(report: VerificationReport, console: Console, *, show_files: bool = True) -> None:
    counts = report.to_dict()["summary"]
    style = "green" if report.valid else "red"
    title = "Static verification passed" if report.valid else "Verification failed"
    console.print(
        Panel(
            Text(
                f"{report.blueprint}\n{counts['error']} errors · {counts['warning']} warnings · {counts['info']} notes",
                style=style,
            ),
            title=title,
            border_style=style,
        )
    )
    metrics = Table(title="Package overview", show_header=False, box=None)
    for key in (
        "files",
        "logical_steps",
        "physical_nodes",
        "block_instances",
        "declared_dependencies",
        "output_artifacts",
        "python_files",
        "python_lines",
        "name_characters",
        "tagline_characters",
    ):
        if key in report.metrics:
            value = str(report.metrics[key])
            if key == "tagline_characters":
                value += " / 80 maximum"
            metrics.add_row(key.replace("_", " "), Text(value))
    console.print(metrics)
    checks = Table(title="Verification coverage", expand=True)
    checks.add_column("Check", style="cyan", no_wrap=True)
    checks.add_column("Result")
    for key, value in report.checks.items():
        checks.add_row(key.replace("_", " "), Text(value))
    console.print(checks)
    if report.findings:
        table = Table(title="Detailed findings", expand=True, show_lines=True)
        table.add_column("Severity", width=8)
        table.add_column("Rule / location", ratio=2, overflow="fold")
        table.add_column("Finding / fix", ratio=4, overflow="fold")
        for finding in report.findings:
            color = {"error": "red", "warning": "yellow", "info": "cyan"}[finding.severity]
            location = finding.path + finding.pointer + (f":{finding.line}" if finding.line else "")
            table.add_row(
                Text(finding.severity.upper(), style=color),
                Text(finding.code + "\n" + location),
                Text(finding.message + ("\nFix: " + finding.fix if finding.fix else "")),
            )
        console.print(table)
    if show_files:
        tree = Tree("Package layout")
        parents = {"": tree}
        for relative in report.files:
            parts = relative.split("/")
            for index, part in enumerate(parts):
                prefix = "/".join(parts[: index + 1])
                parent = "/".join(parts[:index])
                if prefix not in parents:
                    parents[prefix] = parents[parent].add(Text(part))
        console.print(tree)
    console.print(Text("Schema source: " + report.schema_source, style="dim"))
