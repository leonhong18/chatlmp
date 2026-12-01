"""The same scenario from the CLI and over MCP: the edit list's Copy as CLI and Copy as MCP (`POST
/api/sessions/{sid}/reproduce`), written in the agent interface's own syntax (shorthand edits, flags, `mcp.CORE`)."""
from __future__ import annotations

import json
from dataclasses import asdict

from .. import brand
from ..approx import default_settings
from ..engine.scopf import ScopfOptions
from . import store
from .commands.edit import shell_word, shorthand
from .hashing import digest
from .target import parse_edit

COMMANDS = ("dc", "ac", "opf", "scopf")


def reproduce(s, command: str, options=None) -> dict:
    """The CLI command and the MCP call that run `command` (dc, ac, opf, or scopf with `options`, an
    `engine.scopf.ScopfOptions` or its dict) on the session's case with its edits, in order: the scenario the UI shows,
    solved the way the UI solves it. A SCOPF option that differs from its default is a flag (`--reserves asdc`), as is
    the Lab's engine for the command; other session settings that differ from the defaults (the Lab's approximations)
    are not carried: `notes` names them. The MCP call names the command's own tool when a default `chatlmp mcp` lists
    it (`mcp.CORE`: dc, ac, opf), else the `run` tool every server lists: `{"name": "run", "arguments": {"command":
    "scopf", "input": {…}}}`. A cost table the session loaded rides in the MCP call as the edit's `costs`; the command
    line names it as a file instead (`cost_model model=uploaded file=…`), which this writes beside the case's agent
    artefacts (`costs/<hash>.json`: content-addressed, so the same table is the same file)."""
    if command not in COMMANDS:
        raise ValueError(f"command must be one of {', '.join(COMMANDS)}, not {command!r}")
    ops = [parse_edit(op) for op in s.edit_ops()]
    case = s.base_case.id
    defaults = default_settings()
    args: dict = {"case": case, "edits": ops}
    words = [brand.COMMAND, command, "--case", case]
    if command == "scopf":
        opts = options if isinstance(options, ScopfOptions) else ScopfOptions(**(options or {}))
        base = ScopfOptions().model_dump()
        for k, v in opts.model_dump().items():
            if v == base[k]:
                continue
            args[k] = v
            text = json.dumps(v) if isinstance(v, (dict, list)) else f"{v:g}" if isinstance(v, float) else str(v)
            words += [f"--{k.replace('_', '-')}", shell_word(text) if isinstance(v, (dict, list)) else text]
    engine = s.approx.engine(command)
    if engine != defaults.engine(command):  # the Lab's engine choice is a flag of the command
        args["engine"] = engine
        words += ["--engine", engine]
    lines = [shorthand(_costs_file(case, op)) for op in ops]
    words += [f"--edit {shell_word(text)}" for text in lines]
    d, cur = asdict(defaults), asdict(s.approx)
    notes = [f"the session sets {k} = {cur[k]!r} (default {d[k]!r}); the command runs with the default"
             for k in sorted(d) if not k.startswith("engine_") and cur.get(k) != d[k]]
    from .mcp import CORE

    mcp = {"name": command, "arguments": args} if command in CORE else \
        {"name": "run", "arguments": {"command": command, "input": args}}
    return {"command": command, "case": case, "edits": lines, "cli": " ".join(words), "mcp": mcp, "notes": notes}


def _costs_file(case: str, op: dict) -> dict:
    """A cost_model op carrying a table as the command line writes it: the table in a file it names (`file=`)."""
    if op.get("op") != "cost_model" or op.get("costs") is None:
        return op
    path = store.root_for(case) / "costs" / f"{digest(op['costs'], 16)}.json"
    if not path.is_file():
        store.atomic_write(path, json.dumps(op["costs"], indent=1) + "\n")
    return {**{k: v for k, v in op.items() if k != "costs"}, "file": str(path)}
