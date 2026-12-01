"""The core's own help runs on the core alone: every command's `examples` and `next` steps (its `--help`, `commands`,
`schema` and the MCP tool descriptions all print them) name only cases and commands a public install has.

Core examples once gave `--case` a plug-in's case (`hosting --case <plug-in grid>` exited 3, "unknown case", for
anyone without that plug-in). With no plug-in loaded (`CHATLMP_PLUGINS=`, in a subprocess: plug-ins load once per
process), each `--case X` an example or next step gives must be a case the core lists, and each command it names a
core command. Nothing is solved.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys

import pytest

from chatlmp import plugins
from chatlmp.agent.cli import _rewrite

CORE_ALONE = """
import json
from chatlmp import brand, cases, plugins
from chatlmp.agent.ops import owner, registry
ops = registry()
print(json.dumps({"command": brand.COMMAND, "cases": sorted(p.id for p in cases.providers()),
                  "plugins": plugins.names(), "owners": sorted({owner(n) for n in ops}),
                  "ops": {n: [*o.examples, *o.next] for n, o in ops.items()}}))
"""


@pytest.fixture(scope="module")
def core(env) -> dict:
    p = subprocess.run([sys.executable, "-c", CORE_ALONE], env=dict(env, **{plugins.ENV: ""}), capture_output=True,
                       text=True, timeout=300)
    assert p.returncode == 0, p.stderr[-3000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert not doc["plugins"] and doc["owners"] == [plugins.CORE], doc["owners"]  # the core alone, nothing else
    return doc


def _commands(text: str, command: str):
    """Each `<command> <words> …` a help string gives, as its words (up to where a note or a comment starts)."""
    for m in re.finditer(rf"(?<![\w/-]){re.escape(command)} ([^`|#\n;()]*)", text):
        part = m.group(1)
        try:
            words = shlex.split(part)
        except ValueError:  # a quote the note cut in two
            words = part.split()
        if words and not words[0].startswith("<"):  # `chatlmp <command> --help` names no command
            yield _rewrite(words)


def _named(words: list[str], names: set[str]) -> str | None:
    """The command the words start with, the longest match first (`jobs results`, `sweep run`, `edit add`)."""
    for n in (3, 2, 1):
        if len(words) >= n and ".".join(words[:n]) in names:
            return ".".join(words[:n])
    return None


def _case(words: list[str]) -> str | None:
    for i, w in enumerate(words):
        if w == "--case" and i + 1 < len(words):
            return words[i + 1]
        if w.startswith("--case="):
            return w.split("=", 1)[1]
    return None


def test_the_core_alone_lists_its_sample_cases(core):
    assert {"texas2k", "ieee118", "ieee300"} <= set(core["cases"]), core["cases"]


def test_every_core_example_names_a_case_the_core_lists(core):
    """A placeholder (`<id>`, `upload-<id>`) stands for the reader's own case; anything else must be listed."""
    bad = [f"{name}: {text}" for name, texts in core["ops"].items() for text in texts
           for words in _commands(text, core["command"])
           if (case := _case(words)) is not None and "<" not in case and case not in core["cases"]]
    assert not bad, "core examples and next steps name a case the core alone does not list:\n" + "\n".join(bad)


def test_every_core_example_names_a_core_command(core):
    names = {*core["ops"], "mcp"}
    bad = [f"{name}: {text}" for name, texts in core["ops"].items() for text in texts
           for words in _commands(text, core["command"]) if _named(words, names) is None]
    assert not bad, "core examples and next steps name a command the core alone does not have:\n" + "\n".join(bad)
