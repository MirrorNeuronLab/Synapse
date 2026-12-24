"""The documented commands exist, with the options they are shown with."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from typer.main import get_command

from synapsy.cli import app

ROOT = Path(__file__).parents[1]
PAGES = ["README.md", "INSTALL.md", "docs/reference.md", "src/synapsy/skills/synapsy/SKILL.md"]


def documented(page: str) -> list[list[str]]:
    text = (ROOT / page).read_text(encoding="utf-8")
    blocks = re.findall(r"```sh\n(.*?)```", text, re.DOTALL)
    lines = "\n".join(blocks).replace("\\\n", " ").splitlines()
    commands = [shlex.split(line, comments=True) for line in lines]
    return [words[1:] for words in commands if words[:1] == ["synapsy"]]


@pytest.mark.parametrize("page", PAGES)
def test_documented_commands_exist(page):
    commands = documented(page)
    assert commands
    for words in commands:
        command, rest = get_command(app), list(words)
        while rest and rest[0] in getattr(command, "commands", {}):
            command = command.commands[rest.pop(0)]
        known = {name for item in command.params for name in [*item.opts, *item.secondary_opts]}
        used = {word.split("=")[0] for word in rest if re.match(r"--?[a-z]", word)}
        assert used <= known | {"--help"}, " ".join(["synapsy", *words])


def test_every_update_option_is_documented():
    text = (ROOT / "docs/reference.md").read_text(encoding="utf-8")
    section = text.split("## Update an existing blueprint\n")[1].split("\n## ")[0]
    root = get_command(app)
    for command in (root.commands["update"], root.commands["agent"].commands["update"]):
        for item in command.params:
            if item.param_type_name == "option":
                assert any(f"`{name}" in section for name in item.opts), item.opts
