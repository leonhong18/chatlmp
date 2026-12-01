"""What a market package needs to harden its own ops and adapters, so each does not write it again.

Import it from your tests only (the package never imports it at run time). Usage note, with everything you call:

    from chatlmp_markets import testing as kit

    # 1. The contract, in a process with your plug-in loaded (CHATLMP_PLUGINS names it):
    for op in kit.ops_under("pjm."):
        assert not kit.check_op(op), kit.check_op(op)
    assert not kit.uncovered_reads(get("markets.decompose"), {"market": "pjm", "day": "2026-01-05"}, "pjm")
    assert not kit.check_case_provider(provider)              # sources() on a provider whose files can be rebuilt

    # 2. Adapter fuzz: a parser must parse, or refuse with one of the errors you name, on every malformed file.
    bad = kit.fuzz_parser(my_parse, [good_csv_text], allowed=(ValueError,), seed=20261108, n=300)
    assert not bad, bad[:5]

    # 3. Parameter tables and time adapters.
    for name, rows, want in kit.param_mutations(kit.good_param_rows()): ...   # each: "error", "warning" or "ok"
    for day in kit.dst_days(2026, "EPT"): ...                                 # a base's two change days
    wall = kit.wall_stamp(random.Random(7), "EPT")

    # 4. A sandbox and the core's own hardening helpers (Box, released, Mcp, audit_store, reached, kill), from the
    #    workspace's core checkout (`core_root`).
    #    Your suite's own conftest loads the core's session sandbox and leak guard: `chatlmp.testing.pytest_plugin`.
    env = kit.sandbox_env(tmp_path, "chatlmp_markets.plugin,chatlmp_pjm.plugin")
    procs = kit.core_suite(repo_root, "agent_procs")          # the core's tests/agent_procs.py

    # 5. A valid minimal market to break one thing at a time.
    m = kit.minimal_market("toy", time_base="EPT")

    # 6. The Markets view's invented-data mark on your own sections (frontend-ext/README.md, "Market sections").
    got = kit.ui_marks(core / "frontend", markets_ui, also=[your_ext], market=row, day="2026-01-05", answers={...})
    assert not kit.missing_marks(got), kit.missing_marks(got)

Nothing here contacts a host, reads real market data or touches the shared data folder. It needs only the standard
library and the engine's own dependencies, except `core_suite`, which reads the core's tests from the workspace's
checkout, and `ui_marks`, which runs `node` on that checkout's installed frontend; see docs/guide/markets.md,
"Hardening".
"""
from __future__ import annotations

import csv
import datetime as dt
import functools
import importlib
import io
import random
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# ---- the contract ----------------------------------------------------------------------------------------------------
POINTER = re.compile(r"(?<![\w.-])(?:docs|examples)/[\w./-]+|[\w-]+\.md\b")


def ops_under(prefix: str, *, allow_empty: bool = False) -> list:
    """The registered ops whose names start with `prefix`, sorted. None is an error (LookupError), not an empty list: a
    contract loop over a typo or a plug-in missing from CHATLMP_PLUGINS would otherwise run no assertion and pass.
    Pass `allow_empty=True` only where an empty answer is itself what the test checks."""
    from chatlmp.agent.ops import registry

    found = sorted((o for n, o in registry().items() if n.startswith(prefix)), key=lambda o: o.name)
    if not found and not allow_empty:
        groups = sorted({n.split(".", 1)[0] + "." for n in registry()})
        raise LookupError(f"no registered op starts with {prefix!r}: is its plug-in in CHATLMP_PLUGINS, and is the "
                          f"prefix spelled right? Registered groups: {', '.join(groups) or 'none'}")
    return found


def check_op(op) -> list[str]:
    """What keeps one op from the contract (the core's docs/agents.md "Conformance"), as messages (empty when it
    conforms): examples that parse to
    it and a next step; an output model; an input model that forbids unknown fields; a `hash_extra`; a bool
    `side_effects`; a `partial` output field on a long op; no bare file pointer in its help (agents read help from
    outside the repository, so a pointer needs a command or an inline example beside it)."""
    from chatlmp.agent.cli import _rewrite, build_parser

    out: list[str] = []
    if not op.examples:
        out.append("no examples")
    if not op.next:
        out.append("no next steps")
    parser = build_parser()
    for ex in op.examples:
        try:
            words = shlex.split(ex, comments=True)
            ns = parser.parse_args(_rewrite(words[1:]))
        except (SystemExit, ValueError) as e:
            out.append(f"example does not parse: {ex!r} ({e})")
            continue
        if ns._op != op.name:
            out.append(f"example runs {ns._op}, not {op.name}: {ex!r}")
    if op.output is None:
        out.append("no output model")
    if op.input.model_config.get("extra") != "forbid":
        out.append("its input model must forbid unknown fields (chatlmp.agent.ops.Input)")
    if op.hash_extra is None:
        out.append("no hash_extra: name every data vintage it reads")
    if not isinstance(op.side_effects, bool):
        out.append("side_effects must be declared")
    if op.long and "partial" not in (op.output.model_fields if op.output else {}):
        out.append("a long op's output must have `partial` (a cancelled job says what it finished)")
    for text in [op.summary, *op.next]:
        hit = POINTER.search(text)
        if hit and " e.g. " not in text and "chatlmp " not in text and "python -m" not in text:
            out.append(f"a file pointer ({hit.group(0)}) with no inline example or command beside it: {text[:120]!r}")
    return out


def check_case_provider(provider: Any) -> list[str]:
    """What a case provider must do so a long-lived MCP server reloads it when its files are rebuilt: a `sources()`
    that returns the files it reads (the core's docs/agents.md "Conformance"). Empty when it conforms."""
    fn = getattr(provider, "sources", None)
    if not callable(fn):
        return [f"{getattr(provider, 'id', provider)!r}: no sources(): its files can be rebuilt"]
    try:
        got = list(fn())
    except Exception as e:  # noqa: BLE001 - the message is the finding
        return [f"{getattr(provider, 'id', provider)!r}: sources() failed: {type(e).__name__}: {e}"]
    if not got:
        return [f"{getattr(provider, 'id', provider)!r}: sources() is empty"]
    return []


def recording(inner: Any, base: Any = None) -> tuple[Any, list[tuple]]:
    """A copy of a provider that logs every member called: `(provider, calls)`, each call `(member, *positional
    arguments)`. `base` is the class whose public members are logged (`MarketData` by default)."""
    import copy

    from .data import MarketData

    base = base or MarketData
    calls: list[tuple] = []
    rec = copy.copy(inner)
    members = [n for n in vars(base) if not n.startswith("_") and callable(getattr(base, n))]
    for name in members:
        def wrap(_n=name, _f=getattr(rec, name)):
            @functools.wraps(_f)  # keeps the member's signature: an op asks whether it takes `source`
            def call(*a, **kw):
                calls.append((_n, *a, *kw.values()))
                return _f(*a, **kw)
            return call
        setattr(rec, name, wrap())
    return rec, calls


@contextmanager
def _recording_data(market_id: str, inner: Any) -> Iterator[list[tuple]]:
    from .commands import common

    rec, calls = recording(inner)
    real = common.data_for
    common.data_for = lambda m: rec if m == market_id else real(m)
    try:
        yield calls
    finally:
        common.data_for = real


# A member the op reads -> what `hash_extra` must have read about it.
_STAMPED_BY_VINTAGE = ("prices", "constraints", "aggregates", "mitigation_cases")
_STAMPED_BY_READ = ("params_dir", "nodes_dir", "archive", "terms", "hour_model", "results_root", "offer_disclosure")


def uncovered_reads(op, inputs: Mapping[str, Any], market_id: str) -> list[str]:
    """The data this op reads, on `inputs`, that its `hash_extra` does not stamp (empty when every vintage it read is
    named). Runs the op's `hash_extra`, then its function, on a recording copy of the market's `MarketData`, so a read
    with no stamp is found mechanically instead of by review."""
    from chatlmp.agent.ops import Ctx, validate

    from .data import data_for

    inp = validate(op, dict(inputs))
    inner = data_for(market_id)
    with _recording_data(market_id, inner) as extra_calls:
        op.hash_extra(inp)
        extra = list(extra_calls)
    with _recording_data(market_id, inner) as fn_calls:
        op.fn(inp, Ctx())
        run = list(fn_calls)
    stamped = {(c[1], *c[2:3]) for c in extra if c[0] == "vintage" and len(c) >= 2}
    read = {c[0] for c in extra}
    out = []
    for c in run:
        name, args = c[0], c[1:]
        if name in _STAMPED_BY_VINTAGE:
            day = next((a for a in args if isinstance(a, dt.date)), None)
            if (name, day) not in stamped and (name, None) not in stamped:
                out.append(f"{op.name} reads {name}({day}) but hash_extra has no vintage({name!r}, {day})")
        elif name in _STAMPED_BY_READ and name not in read:
            out.append(f"{op.name} reads {name}() but hash_extra does not stamp it")
    return sorted(set(out))


# ---- adapter fuzz --------------------------------------------------------------------------------------------------
def csv_variants(text: str, rng: random.Random) -> list[tuple[str, str]]:
    """(name, malformed text) variants of a good CSV: truncated, reordered and dropped columns, repeated rows, hours and
    headers, blank and over-long lines, BOM, CRLF, a NUL, a wrong delimiter, unicode, NaN, huge numbers, an empty file."""
    rows = list(csv.reader(io.StringIO(text)))
    header, body = rows[0] if rows else [], rows[1:]

    def dump(rs: list[list[str]], delim: str = ",") -> str:
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=delim, lineterminator="\n")
        w.writerows(rs)
        return buf.getvalue()

    order = list(range(len(header)))
    rng.shuffle(order)
    cut = rng.randint(0, max(0, len(text) - 1))
    v = [("empty", ""), ("only-header", dump([header])), ("truncated", text[:cut]), ("no-newline", text.rstrip("\n")),
         ("reordered-columns", dump([[r[i] if i < len(r) else "" for i in order] for r in rows])),
         ("dropped-column", dump([r[:-1] for r in rows])),
         ("extra-column", dump([[*header, "extra"], *[[*r, "1"] for r in body]])),
         ("repeated-rows", dump([header, *body, *body])), ("repeated-header", dump([header, header, *body])),
         ("short-row", dump([header, *[r[:1] for r in body[:1]], *body[1:]])),
         ("long-row", dump([header, *[[*r, *["x"] * 50] for r in body[:1]], *body[1:]])),
         ("blank-lines", text.replace("\n", "\n\n")), ("crlf", text.replace("\n", "\r\n")), ("bom", "﻿" + text),
         ("nul", text[:cut] + "\x00" + text[cut:]), ("semicolons", dump(rows, ";")), ("tabs", dump(rows, "\t")),
         ("garbage", "".join(chr(rng.randint(32, 1000)) for _ in range(200))), ("huge-line", "a" * 200000 + "\n" + text)]
    for bad in ("", "nan", "inf", "-1e309", "1e309", "Ω", "NULL", "0x10", "1,000", "'quoted", "--", "9" * 400):
        if body and header:
            at = rng.randrange(len(header))
            copy = [list(r) for r in body]
            r = rng.randrange(len(copy))
            if at < len(copy[r]):
                copy[r][at] = bad
            v.append((f"cell={bad[:8]}", dump([header, *copy])))
    if len(body) > 1:
        v.append(("swapped-rows", dump([header, body[1], body[0], *body[2:]])))
    return v


_STABLE_VARIANTS = ("repeated-rows",)  # variants that add no information: a value from one must be the good text's


def _same(a: Any, b: Any) -> bool:
    """Equal values, for parser results: pandas objects by `equals` on their values (the index a de-duplication keeps
    is not part of the answer), tuples, lists, dicts and dataclasses element by element, anything else by `==` (an
    array-like answer counts only when every element agrees)."""
    import dataclasses

    if type(a) is not type(b):
        return False
    if isinstance(a, (tuple, list)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if dataclasses.is_dataclass(a) and not isinstance(a, type):
        return all(_same(getattr(a, f.name), getattr(b, f.name)) for f in dataclasses.fields(a))
    eq = getattr(a, "equals", None)
    if callable(eq):
        try:
            if hasattr(a, "reset_index"):  # a DataFrame or a Series: compare values, columns and order, not labels
                a, b = a.reset_index(drop=True), b.reset_index(drop=True)
            return bool(a.equals(b))
        except Exception:  # noqa: BLE001 - not comparable: not the same
            return False
    try:
        got = a == b
        return bool(got.all()) if hasattr(got, "all") else bool(got)
    except Exception:  # noqa: BLE001
        return False


def fuzz_parser(parse: Callable[[str], Any], texts: Iterable[str], *, allowed: tuple[type[BaseException], ...],
                seed: int = 20261108, n: int = 200, stable: Iterable[str] = _STABLE_VARIANTS,
                invariant: Callable[[str, Any], str | None] | None = None) -> list[str]:
    """Run `parse` on malformed variants of good `texts`; every outcome must be a value or one of the `allowed`
    exceptions, never anything else. Returns what broke the rule (name, exception or message), empty when clean.

    A value is checked too, since a parser that accepts a bad file and answers wrongly is worse than one that raises:
    - on a `stable` variant (by default "repeated-rows": the good file with its rows repeated), the value must equal the
      good text's, so a parser that silently adds repeated rows is reported; pass `stable=()` to keep only the
      exception rule;
    - `invariant(variant_name, value)`, when given, returns a message for a value that breaks your own rule (a column
      that must be present, a count that must not change), or None."""
    rng = random.Random(seed)
    goods = list(texts)
    keep = set(stable)
    want: dict[int, Any] = {}
    bad = []
    for _ in range(n):
        i = rng.randrange(len(goods))
        name, text = rng.choice(csv_variants(goods[i], rng))
        try:
            got = parse(text)
        except allowed:
            continue
        except Exception as e:  # noqa: BLE001 - the finding
            bad.append(f"{name}: {type(e).__name__}: {e}")
            continue
        if name in keep:
            if i not in want:
                try:
                    want[i] = (True, parse(goods[i]))
                except Exception:  # noqa: BLE001 - a good text that does not parse has nothing to compare with
                    want[i] = (False, None)
            ok, ref = want[i]
            if ok and not _same(got, ref):
                bad.append(f"{name}: parsed to a different value than the good text, with no error (repeated rows "
                           "added or kept instead of refused or de-duplicated)")
        if invariant is not None:
            msg = invariant(name, got)
            if msg:
                bad.append(f"{name}: {msg}")
    return bad


# ---- parameter tables ----------------------------------------------------------------------------------------------
HEADER = ("key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section", "url", "confidence",
          "note")


def good_param_rows() -> list[dict[str, str]]:
    """Three cited, well-formed, non-overlapping rows of one parameter table (`params.reader` format)."""
    cite = {"doc": "Synthetic manual", "version": "v1", "section": "§2.4", "url": "https://example.org/m",
            "confidence": "high", "note": ""}
    return [dict(key="reserves.spin", value="1200", unit="MW", effective_from="2026-01-01", effective_to="2026-01-31", **cite),
            dict(key="reserves.spin", value="1350", unit="MW", effective_from="2026-02-01", effective_to="", **cite),
            dict(key="penalty.vrl", value="1500.0", unit="$/MW", effective_from="2026-01-01", effective_to="", **cite)]


def param_csv(rows: Iterable[Mapping[str, str]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n", restval="", extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def param_mutations(rows: list[dict[str, str]]) -> list[tuple[str, list[dict[str, str]], str]]:
    """(name, rows, expected level: "ok", "warning" or "error") for one change each to good rows."""
    def edit(i: int, **kw) -> list[dict[str, str]]:
        return [dict(r, **kw) if j == i else dict(r) for j, r in enumerate(rows)]

    out = [("as-given", [dict(r) for r in rows], "ok")]
    for bad in ("2026-02-30", "2026-13-01", "yesterday", "2026/01/01", "26-01-01", ""):
        out.append((f"bad-from={bad!r}", edit(0, effective_from=bad), "error"))
    for bad in ("2026-02-30", "yesterday", "2026/02/01"):
        out.append((f"bad-to={bad!r}", edit(0, effective_to=bad), "error"))
    for field, bad in (("doc", ""), ("version", ""), ("section", ""), ("confidence", ""), ("confidence", "certain"),
                       ("key", "")):
        out.append((f"missing-{field}={bad!r}", edit(0, **{field: bad}), "error"))
    out += [("to-before-from", edit(0, effective_from="2026-01-20", effective_to="2026-01-10"), "error"),
            ("duplicate-key-from", [*rows, dict(rows[0])], "error"),
            ("overlap-open-ended", [*rows, dict(rows[1], effective_from="2026-03-01", value="1400")], "error"),
            ("overlap-inside", [*rows, dict(rows[0], effective_from="2026-01-10", effective_to="2026-01-12")], "error"),
            ("ends-on-next-start", edit(0, effective_to="2026-02-01"), "ok"),
            ("gap", edit(0, effective_to="2026-01-15"), "warning"),
            ("empty-value", edit(0, value=""), "warning")]
    return out


# ---- time ------------------------------------------------------------------------------------------------------------
def dst_days(year: int, base: str) -> tuple[dt.date, dt.date]:
    """The (spring-forward, fall-back) operating days of a prevailing-time base in `year`, the days an hour label can
    be missing or repeated. A fixed-offset base (UTC, EST) has none: both are the first Sunday of March."""
    from .timeline import hours_in_day

    days = [dt.date(year, 1, 1) + dt.timedelta(days=i) for i in range(366) if (dt.date(year, 1, 1) + dt.timedelta(days=i)).year == year]
    spring = next((d for d in days if hours_in_day(d, base) == 23), None)
    fall = next((d for d in days if hours_in_day(d, base) == 25), None)
    if spring is None or fall is None:
        first = next(d for d in days if d.month == 3 and d.weekday() == 6)
        return first, first
    return spring, fall


def wall_stamp(rng: random.Random, base: str) -> dt.datetime:
    """A naive wall time near a change of the clock half of the time, anywhere in 2026 otherwise."""
    if rng.random() < 0.5:
        d = rng.choice(dst_days(2026, base))
    else:
        d = dt.date(2026, 1, 1) + dt.timedelta(days=rng.randrange(365))
    return dt.datetime(d.year, d.month, d.day, rng.randrange(24), rng.choice((0, 5, 15, 30, 45)))


# ---- a sandbox, and the core's own suites ------------------------------------------------------------------------------
def sandbox_env(root: Path | str, plugins: str, **extra: str) -> dict[str, str]:
    """The environment for a subprocess of a test: every Chat LMP path inside `root`, no settings file, `plugins`
    loaded (`CHATLMP_PLUGINS`). Pass it explicitly; never let a subprocess inherit a bare environment."""
    import os

    from chatlmp.legacy import LEGACY_PREFIX, PREFIX

    root = Path(root)
    env = {k: v for k, v in os.environ.items() if not k.startswith((PREFIX, LEGACY_PREFIX))}
    env.update(CHATLMP_SETTINGS="", CHATLMP_DATA=str(root / "data"), CHATLMP_AGENT_DATA=str(root / "agent"),
               CHATLMP_PLUGINS=plugins)
    env.update(extra)
    for k in ("CHATLMP_DATA", "CHATLMP_AGENT_DATA"):
        Path(env[k]).mkdir(parents=True, exist_ok=True)
    return env


def core_root(repo_root: Path | str) -> Path:
    """The core's checkout a market package is developed in: the root of the uv workspace `repo_root` sits in (the
    nearest folder at or above it whose `pyproject.toml` is the `chatlmp` project, with the core's `tests/` and
    `frontend/` beside it). Nothing is cloned or fetched. Raises `RuntimeError` when `repo_root` is not inside such a
    checkout (an installed package: the core's wheels do not ship its tests or its frontend sources)."""
    import tomllib

    start = Path(repo_root).resolve()
    for folder in (start, *start.parents):
        project = folder / "pyproject.toml"
        if not project.is_file():
            continue
        try:
            name = tomllib.loads(project.read_text()).get("project", {}).get("name")
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if name == "chatlmp" and (folder / "tests").is_dir():
            return folder
    raise RuntimeError(f"{start} is not inside a checkout of the core (a folder whose pyproject.toml is the chatlmp "
                       "project, with its tests/): develop the package in the repository's workspace")


core_clone = core_root  # the name market packages' suites already call


def core_suite(repo_root: Path | str, name: str):
    """A module of the core's `tests/` (`agent_procs`, `test_agent_cli_fuzz`, …), so a plug-in's hardening tests reuse
    the core's helpers instead of copying them. The core's wheel does not ship its tests, so this reads them from the
    workspace's checkout (`core_root`)."""
    tests = core_clone(repo_root) / "tests"
    if str(tests) not in sys.path:
        sys.path.append(str(tests))
    return importlib.import_module(name)


def mcp_error_paths(repo_root: Path | str, root: Path | str, env: Mapping[str, str], tools: Iterable[Mapping]) -> list:
    """The core's MCP error-path check (its tests/test_agent_mcp_load.py) on a plug-in's own tools, in a server with
    your plug-ins loaded (`env`, from `sandbox_env`): every tool's unknown, null and wrong-type arguments answer the
    structured error the core's check names, a non-object argument and an unknown tool or method answer JSON-RPC
    errors, and the server still serves afterwards. `tools` are `tools/list` entries (yours only); `root` a fresh
    folder for the server's box. Returns what went wrong, empty when everything held. The core's own test runs the core
    alone, so a plug-in's tools need this one."""
    load = core_suite(repo_root, "test_agent_mcp_load")
    procs = core_suite(repo_root, "agent_procs")
    tools = [dict(t) for t in tools]
    box = procs.Box(Path(root), dict(env))
    m = box.mcp("--all-tools")
    original = load._reference
    load._reference = lambda: tools
    try:
        m.init()
        calls = load._error_calls(m)
        rpc = [m.call_msg(t["name"], "not an object") for t in tools] + [
            m.call_msg("no_such_tool", {}), m.message("tools/call", {"arguments": {}}), m.message("no/such/method")]
        alive = [m.call_msg("version", {}), m.message("ping")]
        m.send(*[c for c, _ in calls], *rpc, *alive)  # all at once: a thread per call
        got = m.collect([c["id"] for c, _ in calls] + [r["id"] for r in rpc] + [a["id"] for a in alive])
        m.request("tools/call", {"name": "commands", "arguments": {}})  # still serving
    finally:
        load._reference = original
        m.close()
    wrong: list = []
    for c, code in calls:
        err = procs.tool_error(got[c["id"]])
        if code == "unknown":  # the unknown argument is named, not just some other problem with the call
            if err is None or err["code"] != "invalid_input" or "__bogus__" not in err["message"]:
                wrong.append((c["params"]["name"], c["params"].get("arguments"), err))
        elif err is None or err["code"] != code:
            wrong.append((c["params"]["name"], c["params"].get("arguments"), err))
    for r in rpc:
        if (got[r["id"]].get("error") or {}).get("code") not in (-32602, -32601):
            wrong.append(("json-rpc", r.get("params"), got[r["id"]]))
    if procs.tool_error(got[alive[0]["id"]]) is not None or got[alive[1]["id"]].get("result") != {}:
        wrong.append(("alive", None, [got[a["id"]] for a in alive]))
    return wrong


# ---- the Markets view's invented-data mark: a panel showing invented data says so --------------------------------------
MARK_SYNTHETIC = "SYNTHETIC: invented data for the marks check. Never present these numbers as real."
MARK_ISSUE = "MARKS-CHECK ISSUE: a row the check invented"
MARK_NOTE = "MARKS-CHECK NOTE: what the check says the market's package says"
MARK_CREDIT = "MARKS-CHECK CREDIT: the line the check says the market's terms require"
_MARK_NAME = {"synthetic": "invented-data mark (`synthetic`)", "issues": "issues", "notes": "market_notes",
              "credit": "credit"}


def marks_for(op: str | None = None) -> dict[str, str]:
    """The four marks `stamp_marks` writes into the document of `op` ("synthetic", "issues", "notes", "credit"): each
    names the op, so a piece that reads two documents is seen to show each one's (MARK_* when `op` is None)."""
    if op is None:
        return {"synthetic": MARK_SYNTHETIC, "issues": MARK_ISSUE, "notes": MARK_NOTE, "credit": MARK_CREDIT}
    return {"synthetic": f"SYNTHETIC: invented data for the marks check, in {op}. Never present these numbers as real.",
            "issues": f"MARKS-CHECK ISSUE: a row of {op} the check invented",
            "notes": f"MARKS-CHECK NOTE: what the check says of {op}",
            "credit": f"MARKS-CHECK CREDIT: the line the check says the terms require on {op}"}


def stamp_marks(doc: Mapping[str, Any], op: str | None = None) -> dict:
    """A copy of an op's document marked as invented, with one issue, one market note and the credit its market's terms
    require (`marks_for(op)`): what the marks check feeds the view, so that each piece of it that reads the document
    can be seen to show them."""
    marks = marks_for(op)
    out = dict(doc)
    out["synthetic"] = marks["synthetic"]
    out["issues"] = [marks["issues"]]
    out["market_notes"] = [marks["notes"]]
    out["credit"] = marks["credit"]
    prov = dict(out.get("provenance") or {})
    prov.update(synthetic=True, basis="synthetic")
    out["provenance"] = prov
    return out


def ui_marks(core_frontend: Path | str, markets_ext: Path | str, *, market: Mapping[str, Any], answers: Mapping[str, Any],
             also: Iterable[Path | str] = (), day: str | None = None,
             default: Mapping[str, Any] | None = None, stamp: bool = True, timeout: float = 300.0) -> dict:
    """Render the Markets view's generic panels and every section registered for `market` (one row of `markets list
    --market <id>`) without a browser, each piece on its own, with every request answered from `answers`: keyed by op
    name for any op route (`/api/markets/op/<name>` or your package's `/api/<route>/op/<name>`), else by URL path; with
    `default` for any other request; an op with neither is refused and listed as unanswered. Each document is stamped
    with its own marks first (`stamp_marks(doc, key)`) unless `stamp=False`. `markets_ext` is chatlmp-markets'
    `frontend-ext` (its `kit/marks.mjs` does the rendering) and `also` your extension directories, loaded after it as
    `CHATLMP_UI_EXT` lists them. `core_frontend` is the core checkout's `frontend/` with its `node_modules`
    (frontend-ext/README.md, "Checking it"). Returns `{panels: {id: piece}, sections: {id: piece}, unknown_panels}`,
    piece = `{text, asked, answered, unanswered, errors}` (`answered`: the keys that served a document, `*` for
    `default`); pass it to `missing_marks`. Raises `RuntimeError` when node or the frontend is missing.

        result = kit.ui_marks(CORE / "frontend", markets_ui, also=[EXT], market=row, day="2026-01-05",
                              answers={"markets.decompose": doc, "pjm.subzones": sub})
        assert not kit.missing_marks(result), kit.missing_marks(result)
    """
    import json
    import os
    import shutil

    core_frontend, markets_ext = Path(core_frontend), Path(markets_ext)
    script = markets_ext / "kit" / "marks.mjs"
    node = shutil.which("node")
    if node is None or not (core_frontend / "node_modules" / "vite").is_dir() or not script.is_file():
        raise RuntimeError(f"the marks check needs node, {core_frontend / 'node_modules'} and {script}")
    fix = (lambda d, key: stamp_marks(d, key) if stamp and d is not None and not d.get("error") else d)
    payload = {"market": dict(market), "day": day,
               "answers": {k: fix(v, k) for k, v in answers.items()}, "default": fix(default, None)}
    from chatlmp.legacy import LEGACY_PREFIX, PREFIX

    env = {k: v for k, v in os.environ.items() if not k.startswith((PREFIX, LEGACY_PREFIX))}
    env["CHATLMP_UI_EXT"] = os.pathsep.join(str(Path(p).resolve()) for p in (markets_ext, *also))
    p = subprocess.run([node, str(script), str(core_frontend)], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, cwd=str(core_frontend), timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"the marks check failed to run: {p.stderr[-3000:]}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def missing_marks(result: Mapping[str, Any], *, panels: Iterable[str] = ("synthetic", "issues", "notes", "credit"),
                  sections: Iterable[str] = ("synthetic",)) -> list[str]:
    """What `ui_marks` found missing, in words: each generic panel and each section that read a stamped document and
    does not show that document's own marks (`panels`, `sections`: which of "synthetic", "issues", "notes", "credit" to
    require; a generic panel shows all four),
    each request the check had no answer for (so nothing would go untested because it was not given), and each panel
    of the view the check does not know. Empty when every piece shows them. A piece that read only refusals you gave
    (`{"error": ...}` answers) has no result to mark."""
    need = {"panel": tuple(panels), "section": tuple(sections)}
    out = [f"panel {p}: the marks check does not render it (add it to frontend-ext/kit/marks.mjs, PANELS)"
           for p in result.get("unknown_panels", [])]
    for kind, items in (("panel", result.get("panels", {})), ("section", result.get("sections", {}))):
        for name, piece in items.items():
            text = piece.get("text", "")
            errs = f"; it raised {piece['errors'][:3]}" if piece.get("errors") else ""
            for key in piece.get("unanswered", []):
                out.append(f"{kind} {name} asked for {key} and the check had no answer: pass its document in answers "
                           f"(keyed {key!r}), or a refusal ({{'error': ...}}) if it should be refused")
            for key in piece.get("answered", []):
                marks = marks_for(None if key == "*" else key)
                gone = [_MARK_NAME[w] for w in need[kind] if marks[w] not in text]
                if gone:
                    out.append(f"{kind} {name} read {key} and shows no {', no '.join(gone)} of it{errs}")
    return out


# ---- a minimal market ----------------------------------------------------------------------------------------------
def minimal_market(market_id: str = "toy", **over: Any):
    """A valid one-area market with a single-bus reference, a dispatch run, one DA pass and an energy, loss and
    congestion component: the smallest thing `Market` accepts, to break one thing at a time."""
    from dataclasses import replace

    from .model import Area, Component, Location, Market, Pass, Reference, Run, Rung

    bus = Reference("bus", bus="REF")
    m = Market(id=market_id, title=f"Synthetic market {market_id}", display_tz="UTC",
               areas=(Area("A", "east", bus, bus, "energy"),), locations=(Location("N1", "node", "A"),),
               runs=(Run("dispatch", "dispatch", (), "pen.d", "free", None, {"energy", "loss", "congestion"}),),
               da_passes=(Pass("p", "bids", "free", None, ("dispatch",), None, True),),
               components=(Component("energy", {"prices": "energy"}, {"prices": 1}),
                           Component("loss", {"prices": "loss"}, {"prices": 1}),
                           Component("congestion", {"prices": "congestion"}, {"prices": 1})),
               ladder=(Rung("E0", "|LMP - Σ components|", "within rounding", ("prices",)),))
    return replace(m, **over) if over else m


__all__ = ["MARK_CREDIT", "MARK_ISSUE", "MARK_NOTE", "MARK_SYNTHETIC", "check_case_provider", "check_op", "core_clone", "core_root",
           "core_suite",
           "csv_variants", "dst_days", "fuzz_parser", "good_param_rows", "marks_for", "mcp_error_paths", "minimal_market",
           "missing_marks",
           "ops_under",
           "param_csv", "param_mutations", "recording", "sandbox_env", "stamp_marks", "ui_marks", "uncovered_reads",
           "wall_stamp"]
