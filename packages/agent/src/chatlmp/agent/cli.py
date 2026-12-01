"""The command line: every registered command as a subcommand, its flags generated from the input model.

    chatlmp <command> [flags]          JSON on stdout, progress on stderr, exit code by error kind
    chatlmp <command> --help           flags, examples and the usual next step
    chatlmp guide                      how it all works, as plain text (the one output that is not JSON)

Flags follow the input schema (`chatlmp schema <command>`): `field_name` is `--field-name`; booleans are
switches; `edits` is the repeatable `--edit`; groups take `kind:id` (`--source area:7`); `--input` takes the
whole input as JSON (or @file). See docs/agents.md.
"""
from __future__ import annotations

import argparse
import contextlib
import enum
import json
import os
import sys
import textwrap
import types
import typing
from pathlib import Path

from pydantic import BaseModel

from .. import brand
from .errors import EXIT, AgentError, from_exception
from .output import plain

POSITIONAL = ("id", "command", "files", "spec", "date", "station")
FORMATS = ("json", "table", "parquet")
TEXT = {"guide": ("text", "json")}  # commands whose default output is plain text, and the formats they offer
# The top-level help lists the commands by area, several to a line, so a new command costs no line of its own (the help
# stays within 80 lines: tests/test_agent_contract.py). An op's `group` gives its area; solves that run as jobs are
# the studies; a group not named here lists under its own name.
AREAS = {"solve": "solve", "sensitivities": "solve", "scale": "scenarios", "compare": "scenarios",
         "cases": "data", "model": "data", "snapshots": "data", "runs": "data", "jobs": "agent",
         "discover": "agent"}  # any other group (a plug-in's) is its own area, after these
AREA_ORDER = ("solve", "studies", "scenarios", "market", "data", "agent")


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # argparse's own errors become typed usage errors
        raise AgentError("usage", message, f"`{self.prog} --help`")


def _unwrap(ann):
    """(base type, is_list, optional) of an annotation."""
    origin = typing.get_origin(ann)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return _unwrap(args[0])
        if all(a in (int, str) for a in args):
            return str, False
        lists = [a for a in args if typing.get_origin(a) is list]
        return (lists[0] if lists else args[0]), False
    if origin is list:
        return typing.get_args(ann)[0] if typing.get_args(ann) else str, True
    return ann, False


def _flag(name: str) -> str:
    return "--" + ("edit" if name == "edits" else name.replace("_", "-"))


def _group(v: str):
    from .target import _value

    x = _value(v)
    if not isinstance(x, dict):
        raise argparse.ArgumentTypeError(f"{v!r}: use kind:id, e.g. area:7, bus:5001, zone:3 or buses:1,2,3")
    return x


def _json_or_str(v: str):
    try:
        return json.loads(v)
    except json.JSONDecodeError:
        return v


def _choices(base) -> list[str] | None:
    """The values a Literal or Enum of strings allows, for the help (the input model refuses any other: invalid_input,
    as over MCP)."""
    if typing.get_origin(base) is typing.Literal:
        values = list(typing.get_args(base))
    elif isinstance(base, type) and issubclass(base, enum.Enum):
        values = [m.value for m in base]
    else:
        return None
    return values if values and all(isinstance(v, str) for v in values) else None


def add_fields(p: argparse.ArgumentParser, model: type[BaseModel], positional: list[str]) -> None:
    from .target import Group

    for name, f in model.model_fields.items():
        base, is_list = _unwrap(f.annotation)
        if typing.get_origin(base) is list:
            base, is_list = typing.get_args(base)[0], True
        help_ = (f.description or "").replace("%", "%%")
        if name in positional:
            # optional to argparse so --input can supply it; the input model still requires it
            p.add_argument(name, nargs="*" if is_list else "?", default=None, help=help_)
            continue
        flag = _flag(name)
        dest = name
        if base is bool:
            if f.default is True:  # the field describes what is on; this flag turns it off
                p.add_argument("--no-" + name.replace("_", "-"), dest=dest, action="store_false", default=None,
                               help=f"turn off: {help_}" if help_ else f"turn {name} off")
            else:
                p.add_argument(flag, dest=dest, action="store_true", default=None, help=help_)
        elif not is_list and _choices(base) is not None:  # shown as argparse shows choices; the model refuses others
            p.add_argument(flag, dest=dest, metavar="{" + ",".join(_choices(base)) + "}", default=None, help=help_)
        elif is_list:
            conv = _group if base is Group else (str if name == "edits" else _json_or_str)
            p.add_argument(flag, dest=dest, action="append", type=conv, default=None,
                           help=help_ + (" (repeatable)" if help_ else "repeatable"))
        elif base is Group or (isinstance(base, type) and issubclass(base, BaseModel) and base.__name__ == "Group"):
            p.add_argument(flag, dest=dest, type=_group, default=None, help=help_ + " (kind:id)")
        elif base in (int, float, str):
            p.add_argument(flag, dest=dest, type=base, default=None, help=help_)
        else:  # a nested model, dict or literal: JSON, or a plain string for literals
            p.add_argument(flag, dest=dest, type=_json_or_str, default=None, help=help_ + " (JSON)")


def _areas(ops) -> list[tuple[str, list[str]]]:
    """The top-level command words by area (see AREAS), in AREA_ORDER."""
    area: dict[str, str] = {}
    for op in ops.values():
        area.setdefault(op.name.split(".")[0], "studies" if op.group == "solve" and op.long else
                        AREAS.get(op.group, op.group))
    by: dict[str, list[str]] = {}
    for w in sorted(area):
        by.setdefault(area[w], []).append(w)
    return [(a, by[a]) for a in [*(a for a in AREA_ORDER if a in by), *sorted(a for a in by if a not in AREA_ORDER)]]


def _command_list(ops, c: str, width: int = 100) -> str:
    """The top-level help's command list: one line or two per area, every command word by name."""
    out = [f"commands by area (`{c} <command> --help` for each):"]
    for a, words in [*_areas(ops), ("mcp", None)]:
        if words is None:  # main() starts the server before parsing (it owns stdin and stdout)
            body = [f"the MCP server on stdio: every command as a tool (`{c} mcp --help`)"]
        else:
            body = textwrap.wrap(", ".join(words) + (" (jobs)" if a == "studies" else ""), width - 13,
                                 break_on_hyphens=False)
        out += [f"  {a:<11}{body[0]}", *(" " * 13 + b for b in body[1:])]
    return "\n".join(out)


def build_parser():
    from .ops import registry

    c = brand.COMMAND
    ops = registry()
    root = _Parser(prog=c, description=f"{brand.DISPLAY_NAME}: power flow, sensitivities, sweeps and tuning "
                   "for agents and people. JSON on stdout; see docs/agents.md.",
                   epilog=_command_list(ops, c) + f"\n\nStart with `{c} guide` (how it works, one page), then "
                          f"`{c} commands` and `{c} <command> --help`.",
                   formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = root.add_subparsers(dest="_cmd", metavar="<command>", parser_class=_Parser,
                               help="one of the commands listed by area below")
    groups: dict[str, argparse._SubParsersAction] = {}
    for op in sorted([*ops.values(), None], key=lambda o: o.name if o else "mcp"):
        if op is None:  # main() starts the server before parsing; a choice here so argparse knows the word
            subs.add_parser("mcp", description=f"The MCP server on stdio: every command as a tool (`{c} mcp --help`)")
            continue
        words = op.name.split(".")
        parent = subs
        for depth, w in enumerate(words[:-1]):
            key = ".".join(words[: depth + 1])
            if key not in groups:
                listed = {} if parent is subs else {"help": f"{w} commands"}  # the root lists words by area
                gp = parent.add_parser(w, formatter_class=argparse.RawDescriptionHelpFormatter, **listed)
                groups[key] = gp.add_subparsers(dest=f"_cmd{depth + 1}", metavar="<subcommand>", parser_class=_Parser)
            parent = groups[key]
        epilog = ""
        if op.examples:
            epilog += "examples:\n" + "\n".join(f"  {e}" for e in op.examples)
        if op.next:
            epilog += "\n\nnext:\n" + "\n".join(f"  {n}" for n in op.next)
        listed = {} if parent is subs else {"help": op.brief}  # the group's list: one bounded line each
        aliases = [a for a in op.aliases if "_" not in a]
        sp = parent.add_parser(words[-1], aliases=aliases, epilog=epilog,
                               description=op.summary + (f" (also: {', '.join(aliases)})" if aliases else ""),
                               formatter_class=argparse.RawDescriptionHelpFormatter, **listed)
        sp.set_defaults(_op=op.name)
        pos = [n for n in POSITIONAL if n in op.input.model_fields and op.input.model_fields[n].is_required()]
        add_fields(sp, op.input, pos)
        sp.add_argument("--input", dest="_input", metavar="JSON", default=None,
                        help="the whole input as JSON, @file.json or - (stdin)")
        # parquet writes element tables: only solves, jobs and presented frames (compare) have them
        formats = TEXT.get(op.name, FORMATS if (op.targeted or op.long or op.present) else FORMATS[:2])
        sp.add_argument("--format", dest="_format", choices=formats, default=formats[0],
                        help=f"output format (default {formats[0]})")
        if "parquet" in formats:
            sp.add_argument("--out", dest="_out", metavar="DIR", default=None,
                            help="with --format parquet: the directory to write")
        if op.long:
            sp.add_argument("--detach", dest="_detach", action="store_true",
                            help="start the job and return its handle at once")
            sp.add_argument("--wait", dest="_wait", type=float, default=None,
                            help="wait this many seconds, then return the job handle if it is still running (exit 6)")
    return root


def _inputs(ns: argparse.Namespace) -> dict:
    doc: dict = {}
    if ns._input:
        src = ns._input
        how = "`--input @<file>` takes a JSON file; `--input -` reads stdin, or give the JSON itself"
        try:
            text = sys.stdin.read() if src == "-" else (Path(src[1:]).read_text() if src.startswith("@") else src)
        except FileNotFoundError:  # the caller's own file: not_found, as a missing --edits-file or spec file is
            raise AgentError("not_found", f"--input {src}: no file {src[1:]!r}",
                             f"check the path (a relative one starts in the working directory); {how}") from None
        except IsADirectoryError:
            raise AgentError("usage", f"--input {src}: {src[1:]!r} is a directory, not a JSON file",
                             f"name a file in it; {how}") from None
        except OSError as e:  # unreadable (permissions, a name too long): the command line's problem
            raise AgentError("usage", f"--input {src}: cannot read {src[1:]!r} ({e.strerror or e})", how) from None
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as e:
            raise AgentError("invalid_input", f"--input is not JSON: {e}") from None
        if not isinstance(doc, dict):
            kind = {list: "an array", str: "a string", bool: "a boolean", type(None): "null"}.get(type(doc), "a number")
            raise AgentError("invalid_input", f"--input is {kind}, not a JSON object of the command's inputs",
                             f"e.g. --input '{{\"case\": \"ieee118\"}}'; `{brand.COMMAND} schema <command>` lists them")
    for k, v in vars(ns).items():
        if k.startswith("_") or v is None or v == []:
            continue
        doc[k] = v
    return doc


def _rewrite(argv: list[str]) -> list[str]:
    """Shorthands: `tune spec.yaml` is `tune run spec.yaml`, `sweep spec.yaml` is `sweep run spec.yaml`, and
    `--version` is `version`."""
    if len(argv) >= 2 and argv[0] in ("tune", "sweep") and argv[1].endswith((".yaml", ".yml", ".json")):
        return [argv[0], "run", *argv[1:]]
    if argv and argv[0] == "--version":
        return ["version", *argv[1:]]
    return argv


_results = None  # the real stdout while main() runs a command with fd 1 pointed at stderr (_stdout_aside)


@contextlib.contextmanager
def _stdout_aside():
    """Run a command with fd 1 (and sys.stdout) pointed at stderr, its result going to a copy of the real stdout: a
    library that writes to fd 1 (highspy 1.16's `Highs()` prints a banner before `output_flag` applies), in this
    process or in a worker process it starts (workers inherit fd 1), cannot corrupt the one JSON document. The MCP
    server does the same for its whole life (agent/mcp.py). A replaced sys.stdout (a caller's capture) is not fd 1:
    it stays the result stream and nothing moves."""
    global _results
    real = sys.stdout
    try:
        own = real.fileno() == 1
    except (AttributeError, ValueError, OSError):  # io.UnsupportedOperation: a capture with no file descriptor
        own = False
    if not own or _results is not None:
        yield
        return
    real.flush()
    saved = os.dup(1)
    _results = open(saved, "w", encoding=real.encoding, errors=real.errors, closefd=False)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        try:
            _results.close()  # flushes the result onto the real stdout
        finally:
            _flush_c_stdio()  # what a library left in C's stdout buffer goes to stderr, never after the result
            os.dup2(saved, 1)
            os.close(saved)
            sys.stdout, _results = real, None


def _flush_c_stdio() -> None:
    try:
        import ctypes

        ctypes.CDLL(None).fflush(None)
    except Exception:  # noqa: BLE001 - no C library to flush (Windows): nothing was buffered there by us
        pass


def emit(out, fmt: str = "json", stream=None) -> None:
    """One document on stdout: JSON (NaN and infinities as null), a table for people, or a text command's text."""
    stream = stream or _results or sys.stdout
    out = plain(out)
    if fmt == "table":
        from .output import table

        stream.write(table(out) + "\n")
        return
    if fmt == "text":
        stream.write(out["text"].rstrip("\n") + "\n")
        return
    indent = 1 if stream.isatty() else None
    stream.write(json.dumps(out, indent=indent, allow_nan=False) + "\n")


def _fail(out: dict, code: str, message: str, fix: str) -> int:
    """A result that still goes out (a diverged solve, a job handle, a cancelled job's partial result) with a
    non-zero exit: it carries `error` like every non-zero exit does."""
    out["error"] = AgentError(code, message, fix).payload()["error"]
    return EXIT[code]


def _echo(doc: dict) -> None:
    p = doc.get("progress") or {}
    eta = f", eta {p['eta_s']} s" if p.get("eta_s") is not None else ""
    sys.stderr.write(f"\r{doc['id']} {doc['state']} {p.get('done', 0)}/{p.get('total', '?')}{eta}   ")
    sys.stderr.flush()


def main(argv: list[str] | None = None) -> int:
    argv = _rewrite(list(sys.argv[1:] if argv is None else argv))
    if argv and argv[0] == "mcp":  # the server owns stdin/stdout, so it is not an op
        from .mcp import main as mcp_main

        return mcp_main(argv[1:])
    with _stdout_aside():
        return _main(argv)


def _main(argv: list[str]) -> int:
    name = None
    try:
        parser = build_parser()
        if not argv:
            parser.print_help(sys.stderr)
            raise AgentError("usage", "no command given", f"`{brand.COMMAND} guide` explains the tool; "
                             f"`{brand.COMMAND} --help` lists the commands")
        with contextlib.redirect_stdout(_results or sys.stdout):  # --help prints on the real stdout, as argparse does
            ns, extra = parser.parse_known_args(argv)
        name = getattr(ns, "_op", None)
        if not name:
            raise AgentError("usage", "incomplete command", f"`{brand.COMMAND} {' '.join(argv)} --help`")
        if extra:  # argparse would point at the top-level help; the fix names this command's own
            raise AgentError("usage", f"unrecognized arguments: {' '.join(extra)}")
        return run(name, _inputs(ns), ns._format, getattr(ns, "_out", None), getattr(ns, "_detach", False),
                   getattr(ns, "_wait", None))
    except AgentError as e:  # errors are JSON whatever the format
        emit(e.payload(name))
        return e.exit_code
    except KeyboardInterrupt:  # the shell's convention for Ctrl-C, not 7: nothing was asked to cancel a job
        emit(AgentError("cancelled", "interrupted", f"run it again (finished solves are cached); a long command's job "
                        f"keeps what finished: `{brand.COMMAND} jobs list`").payload(name))
        return 130
    except SystemExit as e:  # --help
        return int(e.code or 0)
    except Exception as e:  # pragma: no cover - reported, never a traceback on stdout
        err = from_exception(e)
        emit(err.payload(name))
        return err.exit_code


def run(name: str, inputs: dict, fmt: str = "json", out_dir: str | None = None, detach: bool = False,
        wait: float | None = None) -> int:
    from . import jobs
    from .hashing import SCHEMA_VERSION
    from .ops import evaluate, get, present, validate

    op = get(name)
    if fmt == "parquet":
        if not out_dir:
            raise AgentError("usage", "--format parquet needs --out <dir>", f"`{brand.COMMAND} {name.replace('.', ' ')} "
                             "--format parquet --out result` (a folder, created if missing)")
        if op.long and (detach or wait is not None):
            raise AgentError("usage", "--format parquet writes the finished result's tables: it does not combine with "
                             "--detach or --wait", f"start the job with --detach, then `{brand.COMMAND} jobs wait <id>` "
                             f"and run the same command with --format parquet --out <dir> (the finished job answers)")
        if op.long:
            result, done = jobs.submit(op, inputs, echo=_echo if sys.stderr.isatty() else None)
            if not done:
                code = _unfinished(result)
                emit(result)
                return code
            from . import store

            from .frame import Frame
            import numpy as np

            d = store.find_run(result["job"]["id"])
            if not (d / "frame.npz").is_file():
                raise AgentError("usage", f"{op.name} writes its own Parquet tables, in {d}",
                                 f"use --format json; query them with `{brand.COMMAND} sweep results <run> --sql …`")
            with np.load(d / "frame.npz", allow_pickle=False) as z:
                frame = Frame.from_npz(z)
            out = {"command": op.name, "schema_version": SCHEMA_VERSION,
                   "written": write_parquet(frame, out_dir, result.get("notice")),
                   "job": result["job"], "provenance": result.get("provenance"),
                   **({"notice": result["notice"]} if result.get("notice") else {})}
            code = _verdict(out, frame.scalars.get("converged"), result["job"].get("state"))
            emit(out)
            return code
        inp = validate(op, inputs)
        frame, meta = evaluate(op, inp)
        from .frame import Frame

        if not isinstance(frame, Frame):
            raise AgentError("usage", f"{op.name} has no element tables to write", "use --format json")
        res = present(op, frame, inp, meta)
        out = {"command": op.name, "schema_version": SCHEMA_VERSION,
               "written": write_parquet(frame, out_dir, res.get("notice")),
               "provenance": res.get("provenance"), **({"notice": res["notice"]} if res.get("notice") else {})}
        code = _verdict(out, frame.scalars.get("converged"), tries=(res.get("diagnostics") or {}).get("try"))
        emit(out)
        return code
    if op.long:
        result, done = jobs.submit(op, inputs, detach=detach, wait_s=wait,
                                   echo=_echo if (sys.stderr.isatty() and not detach) else None)
        if sys.stderr.isatty() and not detach:
            sys.stderr.write("\n")
        code = 0
        if not done and not detach:
            code = _unfinished(result, wait)
        elif done:
            code = _verdict(result, None, (result.get("job") or {}).get("state"))
        emit(result, fmt)
        return code
    out = run_inline(op, inputs)
    code = _verdict(out, out.get("converged"))
    emit(out, fmt)
    return code


def _verdict(out: dict, converged=None, state: str | None = None, tries: list[str] | None = None) -> int:
    """The exit code of a finished result, whatever its format: a cancelled job's results so far (7) or a diverged AC
    solve (5, the result carries the diagnostics) still go out, with `error` beside them. A diverged solve's `fix` is
    the remedies its own request has not used (`diagnostics.try`, or `tries` where the output has no diagnostics)."""
    if state == "cancelled":
        jid = out["job"]["id"]
        return _fail(out, "cancelled", f"job {jid} was cancelled: these are its results so far",
                     f"`{brand.COMMAND} jobs resume {jid}` continues it")
    if converged is False:
        from .commands.network import or_list

        diag = out.get("diagnostics") or {}
        why = diag.get("message")
        tries = diag.get("try") or tries
        fix = (f"try {or_list(tries)}" if tries else
               f"relax the edits, start from --flat, or solve `{brand.COMMAND} dc`")
        return _fail(out, "solve_failed", "AC solve failed" + (f": {why}" if why else "") + " (diagnostics has the "
                     "last iterations" + ("; hint, what to try" if out.get("hint") else "") + ")", fix)
    return 0


def _unfinished(handle: dict, wait: float | None = None) -> int:
    """The exit code of a job handle returned before the job finished: still running (6) or dead (7)."""
    c, jid = brand.COMMAND, handle["job"]
    if handle["state"] == "lost":
        return _fail(handle, "cancelled", f"job {jid} stopped: its process died", f"`{c} jobs resume {jid}`")
    after = f" after {wait:g} s" if wait is not None else ""
    return _fail(handle, "pending", f"job {jid} is still {handle['state']}{after}",
                 f"`{c} jobs wait {jid}`, then `{c} jobs results {jid}`")


def run_inline(op, inputs: dict) -> dict:
    from .ops import run_op

    return run_op(op, inputs)


def write_parquet(frame, out_dir: str, notice: str | None = None) -> list[str]:
    """Each table as <name>.parquet and the scalars as scalars.json in `out_dir`; `notice`, the case's notice (the
    result's), goes into scalars.json and into each Parquet file's own key-value metadata (`notice`), so every file
    carries it wherever it is read."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from .frame import arrow, with_notice

    d = Path(out_dir).expanduser()
    written = []
    try:  # the caller's directory: one it cannot write (a file there, no permission) is its command line's problem
        d.mkdir(parents=True, exist_ok=True)
        for name, cols in frame.tables.items():
            tbl = with_notice(pa.table({c: arrow(c, v) for c, v in cols.items()}), notice)
            p = d / f"{name}.parquet"
            pq.write_table(tbl, p)
            written.append(str(p))
        scal = {**({"notice": notice} if notice else {}),
                **{k: v for k, v in frame.scalars.items() if not k.startswith("_")}}
        (d / "scalars.json").write_text(json.dumps(scal, indent=1, default=str))
    except OSError as e:
        raise AgentError("usage", f"--out {out_dir}: cannot write the tables there ({e.strerror or e})",
                         "give --out a directory you can write (it is created if missing), e.g. --out ./result") from None
    written.append(str(d / "scalars.json"))
    return written


def legacy_main() -> int:
    """The earlier name's console script (`legacy.LEGACY_COMMAND`, deprecated: removed in 0.2.0): the same CLI and the
    same exit codes, with a note on stderr (never stdout, which carries JSON and the MCP protocol)."""
    from ..legacy import LEGACY_COMMAND

    print(f"note: `{LEGACY_COMMAND}` is deprecated and will be removed in 0.2.0; use `{brand.COMMAND}` "
          f"(and `{brand.MCP_SERVER}` as the MCP server name)", file=sys.stderr)
    return main()


if __name__ == "__main__":
    sys.exit(main())
