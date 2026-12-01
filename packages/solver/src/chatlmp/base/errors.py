"""Typed errors with a fix line and an exit code that says what kind (docs/agents.md, "Output conventions")."""
from __future__ import annotations

from .. import brand

EXIT = {"internal": 1, "usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4, "solve_failed": 5,
        "pending": 6, "cancelled": 7, "refused": 8}

MEANING = {"internal": "a bug: please report it with the command",
           "usage": "the command line is malformed", "invalid_input": "an input is invalid",
           "not_found": "no such case, snapshot, element, run or date",
           "unavailable": "the data is not built yet", "solve_failed": "AC diverged or the OPF is infeasible",
           "pending": "the job is still running", "cancelled": "the job was cancelled or its process died",
           "refused": "a boundary of the agent interface"}


def default_fix(code: str, command: str | None = None) -> str:
    """What to do about an error of this kind, when the code that raised it said nothing more specific."""
    c, words = brand.COMMAND, (command or "").replace(".", " ")
    return {
        "internal": "this is a bug; report the command that caused it",
        "usage": f"`{c} {words} --help`" if words else f"`{c} guide`, then `{c} <command> --help`",
        "invalid_input": (f"`{c} schema {words}` lists the inputs; `{c} {words} --help` has examples" if words else
                          f"`{c} schema <command>` lists the inputs"),
        "not_found": f"list what exists: `{c} cases list`, `{c} cases show <case> --elements branch --query <text>`, "
                     f"`{c} snapshot list`, `{c} jobs list`",
        "unavailable": f"`{c} doctor` says what is missing and how to build it (docs/data.md)",
        "solve_failed": f"relax the edits (load, ratings, outages), or start from `{c} dc`",
        "pending": f"poll `{c} jobs status <id>` or `{c} jobs wait <id>`",
        "cancelled": f"`{c} jobs status <id>` offers `jobs results` when it kept any; `{c} jobs resume <id>` runs it "
                     "again",
        "refused": "see docs/agents.md, \"Boundaries\"",
    }[code]


class AgentError(Exception):
    """An error an agent can act on: `code` (see EXIT), a message, and what to do about it."""

    def __init__(self, code: str, message: str, fix: str | None = None, details: dict | None = None):
        super().__init__(message)
        assert code in EXIT, code
        self.code, self.message, self.fix, self.details = code, message, fix, details or {}

    @property
    def exit_code(self) -> int:
        return EXIT[self.code]

    def payload(self, command: str | None = None) -> dict:
        """`{"error": {code, message, fix, details}}`: `fix` is always there (the code's default when the raiser gave
        none; `command` makes it name the command's own help and schema)."""
        out = {"code": self.code, "message": self.message, "fix": self.fix or default_fix(self.code, command)}
        if self.details:
            out["details"] = self.details
        return {"error": out}


def _in_parser(e: BaseException) -> bool:
    """Whether `e` was raised inside the JSON or YAML parser (its innermost frame), not by the code that called it."""
    from pathlib import Path

    tb = e.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    return tb is not None and Path(tb.tb_frame.f_code.co_filename).parent.name in ("json", "yaml")


def from_exception(e: Exception) -> AgentError:
    """Map engine exceptions onto agent errors (the engine raises KeyError/IndexError/ValueError for bad input)."""
    from ..engine.opf import OPFError
    from ..plugins import PluginError

    if isinstance(e, AgentError):
        return e
    if isinstance(e, PluginError):  # the plug-in set cannot start (docs/extending.md "Plug-ins")
        return AgentError("usage", e.message, e.fix)
    if isinstance(e, OPFError):
        return AgentError("solve_failed", str(e),
                          f"relax the edits (load, ratings, outages) or check `{brand.COMMAND} dc`")
    if isinstance(e, FileNotFoundError):
        return AgentError("unavailable", str(e),
                          f"build or fetch the data first (docs/data.md); `{brand.COMMAND} doctor` says what is "
                          "missing")
    if isinstance(e, KeyError):
        msg = e.args[0] if e.args else str(e)
        return AgentError("not_found", str(msg),
                          f"list what exists with `{brand.COMMAND} cases show <case> --elements …`")
    if isinstance(e, IndexError):
        return AgentError("not_found", str(e),
                          f"element indices are 0-based rows; see `{brand.COMMAND} cases show <case>`")
    if isinstance(e, ValueError):
        return AgentError("invalid_input", str(e))
    if isinstance(e, RecursionError) and _in_parser(e):  # a JSON or YAML document nested too deeply: the input's
        return AgentError("invalid_input", "a JSON or YAML input is nested too deeply to read",
                          "flatten it: edits, specs and tables are a few levels deep")
    if isinstance(e, RuntimeError) and "singular" in str(e).lower():  # SciPy's LU on a network it cannot factor
        return AgentError("solve_failed", f"singular network: {e}",
                          "an open or islanding branch, or an impedance too large to factor; open the branch with "
                          "`branch_status` instead")
    return AgentError("internal", f"{type(e).__name__}: {e}", "this is a bug; report the command that caused it")
