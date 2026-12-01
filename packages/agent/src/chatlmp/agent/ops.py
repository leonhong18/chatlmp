"""The command registry: one definition per command, rendered as a CLI subcommand, an MCP tool and two JSON
Schemas. See docs/agents.md, "Adding a command".

An `Op` has a pydantic input model, a function from validated inputs to a `Frame` (or a plain dict for
commands that solve nothing), and a presenter that turns the frame into the compact JSON an agent reads.
`run_op` adds what every result shares: the run hash, the cache, and the provenance block.
"""
from __future__ import annotations

import datetime as dt
import importlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .. import brand, plugins
from ..engine import parallel as par
from . import store
from .errors import AgentError, from_exception
from .frame import Frame
from .hashing import SCHEMA_VERSION, digest, engine_fingerprint, library_versions, tool_version
from .identity import IDENTIFIED, identify
from .target import Resolved, TargetIn, resolve, session_for

# Inputs that change how a result is shown or run, never what it is: excluded from the run hash.
PRESENTATION = frozenset({"limit", "full", "no_cache", "wait_s", "detach", "format", "out"})
BRIEF_CHARS = 320  # a summary's length in the listings (`Op.brief`): the core's longest fits whole


class Input(BaseModel):
    """Every command's inputs. A text field takes a JSON number too (an interval index, an ID), as the CLI's flag
    does: over MCP an agent sends `7` where the CLI reads `--interval 7`."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, coerce_numbers_to_str=True)


class Shown(Input):
    limit: int = Field(10, ge=1, le=100000, description="rows of each ranked list (top branches, binding constraints …)")
    full: bool = Field(False, description="include every element's values (columnar, the API's layout)")


class NetworkInput(Shown, TargetIn):
    """A network command: a target, plus presentation."""

    no_cache: bool = Field(False, description="solve even when this exact run is cached")


class Output(BaseModel):
    """The envelope every result shares; each command adds its own fields."""

    model_config = ConfigDict(extra="allow")
    command: str
    schema_version: int
    provenance: dict | None = None
    error: dict | None = Field(None, description="with a non-zero CLI exit (a diverged AC solve, a cancelled job): "
                                                 "code, message and fix, beside the result")
    notice: str | None = Field(None, description="the case's notice, its provider's own text, on every result on a "
                                                 "case that has one (absent otherwise): show it, whole, with the "
                                                 "result, and repeat it in any answer that reports the result")


class JobHandle(BaseModel):
    """A job that has not finished (`--detach`, `--wait`, MCP `wait_s`), or one described by `jobs status`."""

    model_config = ConfigDict(extra="allow")
    command: str = Field(description="the job's command")
    schema_version: int
    job: str = Field(description="the job id: `jobs status`, `jobs wait`, `jobs results`, `jobs cancel` take it")
    state: Literal["queued", "running", "done", "failed", "cancelled", "lost"]
    progress: dict | None = Field(None, description="done, total, elapsed_s and eta_s")
    created: float | None = Field(None, description="Unix time")
    updated: float | None = Field(None, description="Unix time")
    dir: str = Field(description="the job's directory: job.json, result.json and its Parquet tables")
    next: list[str] = Field(description="what to run next")
    error: dict | None = Field(None, description="a failed job's error, or why the CLI exited non-zero")
    provenance: dict | None = None


@dataclass
class Ctx:
    """What a command function gets besides its inputs."""

    session: Any = None
    target: Resolved | None = None
    progress: Callable[[int, int], None] | None = None
    cancelled: Callable[[], bool] = lambda: False
    run_dir: Any = None  # a job's directory, for commands that write tables as they go
    parallel: bool = True  # False inside a sweep worker (the pool already runs scenarios in parallel)
    run_hash: str | None = None


@dataclass
class Op:
    name: str  # "dc", "sweep.run": CLI words separated by dots
    summary: str
    input: type[BaseModel]
    fn: Callable[[Any, Ctx], Frame | dict]
    present: Callable[[Frame, Any], dict] | None = None
    output: type[BaseModel] | None = None
    group: str = "solve"
    examples: list[str] = field(default_factory=list)
    next: list[str] = field(default_factory=list)
    targeted: bool = False  # takes a case / snapshot / edits target
    cacheable: bool = False  # a targeted solve whose frame is cached by run hash
    long: bool = False  # runs as a job (progress, cancel, resume)
    job_prefix: str = "job"
    aliases: list[str] = field(default_factory=list)
    mcp: bool = True  # exposed as an MCP tool
    hash_extra: Callable[[Any], dict] | None = None  # more of what the run depends on (e.g. a sweep's case fingerprint)
    hash_inputs: Callable[[Any], dict] | None = None  # the inputs as hashed, when not every field changes the result
    # the case a non-targeted command's result is on (a sweep's, a tune's, a run's it reads): a long one's artefacts are
    # stored under it, and the result carries its notice (`result_cases`)
    case_of: Callable[[Any], str | None] | None = None
    hold_lock: bool = True  # False: the function solves other sessions itself (sens.fd), so do not lock the base one
    side_effects: bool = False  # writes something beyond its own result (a decision, a rebuild, a file): never swept
    reshow: Callable[[dict, Any, Any], dict] | None = None  # a stored dict result shown again with this call's limit
    whole: bool = False  # one document read back whole (an export): over MCP's size cap it is refused, never cut
    narrow: tuple[str, ...] = ()  # inputs that ask for part of the result (`group`): the size cap's fix names them
    per_request: bool = False  # every request is its own run (hash_extra stamps the clock): a resume restarts the job
    # the Runs index (agent/runs.py) for a long command of a kind the core does not list (a plug-in's): the kind its
    # runs list under (default: the command's first word), that kind's title, and a run's label from its inputs
    run_kind: str = ""
    run_title: str = ""
    run_label: Callable[[dict], str | None] | None = None

    @property
    def tool_name(self) -> str:
        return self.name.replace(".", "_").replace("-", "_")

    @property
    def brief(self) -> str:
        """The summary as the listings show it (`commands`, the MCP tool list, the CLI's command list): one line of
        at most BRIEF_CHARS, cut at a word with "…", so a long summary cannot crowd other commands out of a capped
        listing. `schema <command>` and `<command> --help` give the whole."""
        s = " ".join(self.summary.split())
        if len(s) <= BRIEF_CHARS:
            return s
        cut = s[: BRIEF_CHARS - 1]
        return (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,;:(") + "…"

    def input_schema(self) -> dict:
        return self.input.model_json_schema()

    def output_schema(self) -> dict:
        model = self.output or Output
        if not self.long:
            return model.model_json_schema()
        # a job answers with its result when it finished in time, otherwise with its handle
        out = TypeAdapter(model | JobHandle).json_schema()
        return {"type": "object", "description": "the result when the job finished, otherwise its job handle", **out}


_OPS: dict[str, Op] = {}
_COMMAND_WORD = re.compile(r"\bchatlmp\b(?!\.\w)")


def _rebrand(strings: list[str]) -> list[str]:
    """Op.examples and Op.next are written once, by hand, as `chatlmp <sub> ...`; the command name is
    the single hardcoded literal brand.py promises callers they only have to change in one place."""
    if brand.COMMAND == "chatlmp":
        return strings
    return [_COMMAND_WORD.sub(brand.COMMAND, s) for s in strings]


_CLAIMS = plugins.Claims("command")  # names, MCP tool names and aliases: one namespace


def register(op: Op) -> Op:
    who = plugins.owner(plugins.caller())  # the registering module's owner, whatever module `op.fn` is from
    for name in dict.fromkeys([op.name, op.tool_name, *op.aliases]):
        _CLAIMS.claim(name, who)
    op.examples = _rebrand(op.examples)
    op.next = _rebrand(op.next)
    _OPS[op.name] = op
    return op


def owner(name: str) -> str:
    """The plug-in that registered a command (`plugins.CORE` for the core's)."""
    return _CLAIMS.owner(name)


def registry() -> dict[str, Op]:
    _load()
    return _OPS


def get(name: str) -> Op:
    ops = registry()
    if name in ops:
        return ops[name]
    for op in ops.values():
        if name in op.aliases or name == op.tool_name:
            return op
    raise AgentError("usage", f"unknown command {name!r}", f"commands: {', '.join(sorted(ops))} (`{brand.COMMAND} commands`)")


_LOADED = False
_LOAD_LOCK = threading.RLock()
_LOADING = threading.local()


_LOAD_ERROR: Exception | None = None


def _load() -> None:
    """Import every command module once: the core's, then each plug-in's (`Plugin.commands`, in load order). The flag
    is set only when all have registered, under a lock, so a second thread (the MCP server runs one per call) never
    sees a half-filled registry; a command module that looks the registry up while it registers sees it as it stands,
    as before. A plug-in that cannot load fails every later call the same way."""
    global _LOADED, _LOAD_ERROR
    if _LOADED or getattr(_LOADING, "on", False):
        return
    with _LOAD_LOCK:
        if _LOAD_ERROR is not None:
            raise _LOAD_ERROR
        if _LOADED:
            return
        _LOADING.on = True
        try:
            from .commands import (compare, discovery, edit, jobs, n11, network, pypsa, runs,  # noqa: F401
                                   scale, scopf, sens, timeseries, transfer, tune)

            for p, modules in plugins.contributions("commands"):
                with plugins.acting(p):
                    for m in modules:
                        try:
                            importlib.import_module(m)
                        except plugins.PluginError:
                            raise
                        except Exception as e:
                            raise plugins.PluginError(f"plug-in {p.name!r} ({p.module}): its command module {m!r} "
                                                      f"cannot be imported: {type(e).__name__}: {e}") from e
            plugins.validate()  # a second owner of a case, input or session kind stops the start here too
        except plugins.PluginError as e:
            _LOAD_ERROR = e
            raise
        finally:
            _LOADING.on = False
        _LOADED = True


# ---- running ---------------------------------------------------------------------------------------------
def validate(op: Op, inputs: dict | BaseModel) -> BaseModel:
    if isinstance(inputs, BaseModel):
        return inputs
    try:
        return op.input.model_validate(inputs or {})
    except ValidationError as ex:
        errs = [{"field": ".".join(map(str, e["loc"])), "problem": e["msg"]} for e in ex.errors()[:8]]
        raise AgentError("invalid_input", f"{op.name}: " + "; ".join(f"{e['field']}: {e['problem']}" for e in errs),
                         f"see `{brand.COMMAND} schema {op.name}`", {"errors": errs}) from None


def hashed_inputs(inp: BaseModel) -> dict:
    d = inp.model_dump(mode="json", exclude=PRESENTATION | {"case", "snapshot", "edits"})
    return d


def approx_key() -> dict:
    """The session defaults agent solves run with (from the lab's docs/approximations.json, which is not engine
    source, so a lab re-run that flips a default must change the hash)."""
    from ..approx import default_settings

    d = default_settings().as_dict()
    d["ac_warm_start"] = False  # agent sessions always start AC from the case (target.session_for)
    return d


def batchable(op: Op) -> str | None:
    """Why `op` cannot be the command of a sweep or a tune, or None when it can: those run it many times, side by
    side on the worker pool, so it must be a solve (targeted, a job or cached) that writes nothing but its result."""
    if op.group in ("scale", "jobs"):
        return "it runs other commands"
    if op.side_effects:
        return "it writes more than its result (a decision, a rebuild, a snapshot or a file)"
    if not (op.targeted or op.long or op.cacheable):
        return "it is not a solve"
    return None


def run_hash(op: Op, inp: BaseModel, target: Resolved | None) -> str:
    return digest({"engine": engine_fingerprint(), "libs": library_versions(), "approx": approx_key(), "command": op.name,
                   "inputs": op.hash_inputs(inp) if op.hash_inputs else hashed_inputs(inp),
                   "target": None if target is None else target.key,
                   "extra": op.hash_extra(inp) if op.hash_extra else None}, 16)


_RUNNING = {"n": 0, "starts": 0}
_RUN_LOCK = threading.Lock()


def _enter() -> tuple[bool, int]:
    with _RUN_LOCK:
        alone = _RUNNING["n"] == 0
        _RUNNING["n"] += 1
        _RUNNING["starts"] += 1
        return alone, _RUNNING["starts"]


def _leave(token: tuple[bool, int]) -> bool:
    """Whether the call ran with no other call in this process at any time (none running, none started since)."""
    alone, started = token
    with _RUN_LOCK:
        _RUNNING["n"] -= 1
        return alone and _RUNNING["starts"] == started


def evaluate(op: Op, inp: BaseModel, ctx: Ctx | None = None, use_cache: bool = True,
             write_cache: bool = True) -> tuple[Frame | dict, dict]:
    """Run a command's function (through the cache when it is a cacheable solve). Returns (frame, meta) where meta
    carries the target, the run hash and whether it was cached. `use_cache` reads the result cache, `write_cache` writes it."""
    ctx = ctx or Ctx()
    try:
        return _evaluate(op, inp, ctx, use_cache, write_cache)
    except AgentError as e:  # a fix line names the case it is about, never a `<case>` to fill in
        case = getattr(ctx.target, "case_id", None) or getattr(inp, "case", None)
        if case and e.fix:
            e.fix = e.fix.replace("<case>", case)
        raise


def _evaluate(op: Op, inp: BaseModel, ctx: Ctx, use_cache: bool, write_cache: bool) -> tuple[Frame | dict, dict]:
    target = resolve(inp) if op.targeted else None
    rh = run_hash(op, inp, target)
    meta = {"target": target, "run": rh, "cached": False}
    if op.cacheable and use_cache and not getattr(inp, "no_cache", False):
        f = store.cache_get(target.case_id if target else None, rh)
        if f is not None:
            meta["cached"] = True
            return f, meta
    ctx.target, ctx.run_hash = target, rh
    serial, mine, alone = par.serial_tasks(), par.serial_tasks(mine=True), _enter()
    try:
        if op.targeted:
            ctx.session = session_for(target)
        if ctx.session is not None and op.hold_lock:
            with ctx.session.lock:
                out = identify(ctx.session, op.fn(inp, ctx))
        else:
            out = op.fn(inp, ctx)
            if ctx.session is not None:
                with ctx.session.lock:
                    out = identify(ctx.session, out)
    except AgentError:
        raise
    except Exception as e:
        raise from_exception(e) from None
    finally:
        alone = _leave(alone)
    # this call's pool tasks ran in this process: its provenance says so, never the cached frame. Its own thread's
    # tasks are its own; the process count is too unless another call ran at the same time (an MCP server's threads)
    if par.serial_tasks(mine=True) > mine or (alone and par.serial_tasks() > serial):
        meta["pool"] = {"mode": "serial", "reason": par.FALLBACK,
                        "note": "no process pool could start here (an agent sandbox), so its tasks ran one at a time "
                                "in the command's own process: the result is exact, only slower"}
    if op.cacheable and write_cache and isinstance(out, Frame) and not out.scalars.get("partial"):
        # `use_cache=False` (--no-cache) skips the read and refreshes the entry; `write_cache=False` (a sweep's or tune's
        # `cache: false`) writes nothing
        store.cache_put(target.case_id if target else None, rh, out)
    return out, meta


def present(op: Op, frame: Frame | dict, inp: BaseModel, meta: dict) -> dict:
    target = meta.get("target")
    if isinstance(frame, Frame) and target is not None:  # the presenter may name elements from their case
        frame.scalars.setdefault("_case", target.case_id)
    body = op.present(frame, inp) if (op.present and isinstance(frame, Frame)) else (
        frame if isinstance(frame, dict) else dict(frame.scalars))
    body = {k: v for k, v in body.items() if not k.startswith("_")}
    out = {"command": op.name, "schema_version": SCHEMA_VERSION, **body}
    if op.targeted and isinstance(frame, Frame) and not frame.scalars.get(IDENTIFIED):
        # stored by a release before schema 2 (a job's frame.npz): its integers are positions, without names
        out["schema_version"] = 1
        out["note"] = ("stored before schema 2: element ids are positions in the edited network, not case rows, and "
                       "rows carry no `key`; run the command again with --no-cache for case rows and names")
    prov = provenance(op, inp, frame, meta)
    # the notice of every case the result is on (cases/__init__.py): the envelope's, read on every showing, cached or not
    attach_notice(out, result_cases(op, inp, {**out, **({"provenance": prov} if prov else {})}, target))
    if prov is not None:
        out["provenance"] = prov
    return out


def result_cases(op: Op, inp, out: dict, target: Resolved | None = None) -> list[str]:
    """The cases a result is on: its target's; for a command without one, the case its `case_of` names (a sweep's, a
    tune's, the run a command reads); and the case the result names itself, as `case` (an id, or a block with `id`)
    or in its provenance (a comparison's two states, a job's handle)."""
    found: list = [target.case_id] if target is not None else []
    if op.case_of is not None and not op.targeted:
        try:
            found.append(op.case_of(inp))
        except Exception:  # noqa: BLE001 - a run or snapshot gone since: the result's own names still count
            pass
    for block in (out, out.get("provenance")):
        c = block.get("case") if isinstance(block, dict) else None
        found.append(c.get("id") if isinstance(c, dict) else c)
    return list(dict.fromkeys(c for c in found if isinstance(c, str) and c))


def attach_notice(out: dict, cases: list[str]) -> dict:
    """Set `out["notice"]` to the notice of the cases it is on (`cases.notice`, read now: a stored result shows the
    case's notice as it is today), and remove a stale one when none of them has one. With no case known, `out` keeps
    what it has."""
    cases = [c for c in cases if c]
    if not cases:
        return out
    from ..cases import notice

    texts = list(dict.fromkeys(t for t in map(notice, cases) if t))
    if texts:
        out["notice"] = "\n\n".join(texts)
    else:
        out.pop("notice", None)
    return out


def run_op(name: str | Op, inputs: dict | BaseModel | None = None, ctx: Ctx | None = None) -> dict:
    """Validate, evaluate and present one command (no job handling: see jobs.submit for long commands)."""
    op = name if isinstance(name, Op) else get(name)
    inp = validate(op, inputs or {})
    frame, meta = evaluate(op, inp, ctx)
    return present(op, frame, inp, meta)


def provenance(op: Op, inp: BaseModel, frame, meta: dict) -> dict | None:
    t: Resolved | None = meta.get("target")
    if t is None and not op.long:
        return None
    prov = {"tool": {"name": brand.COMMAND, "version": tool_version(), "engine": engine_fingerprint()},
            "run": meta.get("run"), "cached": bool(meta.get("cached")),
            "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    if t is not None:
        prov["case"] = {"id": t.case_id, "fingerprint": t.case_fp}
        prov["snapshot"] = t.snapshot
        prov["edits"] = t.edits
        prov["state"] = t.snapshot_id  # the snapshot id this case + edits would have
    extra = frame.scalars.get("_prov") if isinstance(frame, Frame) else (frame or {}).get("_prov")
    if extra:
        prov.update(extra)
    if meta.get("pool"):  # how this run's pool work ran (never stored with the frame: a cache hit ran none)
        prov["pool"] = meta["pool"]
    seed = getattr(inp, "seed", None)
    if seed is not None:
        prov["seed"] = seed
    return prov


def case_provenance(session) -> dict:
    """What the solved network was: topology hash and the data vintages the case reports."""
    from .hashing import topology_hash

    c = session.case
    vint = {k: c.meta[k] for k in ("source", "built", "vintage", "terms", "source_format", "limits_asof", "archive")
            if isinstance(c.meta.get(k), (str, int, float))}
    return {"topology": topology_hash(session.state.branch_on, session.state.gen_on), "data": vint}


# ---- size bounding (MCP) ---------------------------------------------------------------------------------
def _columnar(node) -> int | None:
    """The row count of a columnar table (a dict whose values are all lists of one length), else None."""
    if not isinstance(node, dict) or not node:
        return None
    lengths = {len(v) for v in node.values() if isinstance(v, list)}
    if len(lengths) != 1 or not all(isinstance(v, list) for v in node.values()):
        return None
    return lengths.pop()


def size_fix(command: str, args: dict | None = None) -> str:
    """How to get the rest of a result the size cap cut, naming only what this command has: `limit`, `full` and its
    `narrow` inputs, Parquet only for a command with element tables (the CLI refuses it for the rest), then the two
    ways that always work. `command` is the command called with `args` (a `jobs results` call names itself, not the
    job's command)."""
    words = command.replace(".", " ")
    try:
        op = get(command)
    except AgentError:
        op = None
    fields = set(op.input.model_fields) if op else set()
    ways = (["lower `limit`"] if "limit" in fields else []) + (["drop `full`"] if "full" in fields else [])
    ways += [f"ask for part of it with `{k}`" for k in (op.narrow if op else ()) if k in fields]
    target = "".join(f" --{k} {v.strip()}" for k in ("case", "snapshot")
                     if isinstance(v := (args or {}).get(k), str) and v.strip())
    if op is not None:  # every other required input, as the CLI takes it (positional or a flag), or a placeholder
        import shlex

        from .cli import POSITIONAL, _flag

        pos, flags = [], []
        for k, f in op.input.model_fields.items():
            if not f.is_required() or k in ("case", "snapshot"):
                continue
            v = (args or {}).get(k)
            vals = v if isinstance(v, list) and v else [v]
            shown = [shlex.quote(str(x).strip()) if isinstance(x, (str, int, float)) and str(x).strip() else f"<{k}>"
                     for x in vals]
            if k in POSITIONAL:
                pos += shown
            else:
                flags += [f"{_flag(k)} {s}" for s in shown]
        target = "".join(f" {p}" for p in pos) + target + "".join(f" {x}" for x in flags)
    if op is not None and op.present is not None:  # a solve: its element tables go to Parquet
        ways.append(f"write every table from a shell: `{brand.COMMAND} {words}{target} --format parquet --out <dir>` "
                    "(the other inputs as flags)")
    ways.append(f"run `{brand.COMMAND} {words}{target}` from a shell (not capped) or start the server with a larger "
                "`--max-bytes`")
    return "; ".join(ways)


def bound(out: dict, max_bytes: int, args: dict | None = None, called: str | None = None) -> dict:
    """Shrink a result to `max_bytes` of JSON: every long list and table is cut to one common fraction of its rows (a
    table by rows, every column to the same length, so it stays a table), the fraction sized to the excess, until the
    result fits; the cut is reported, with a fix for the inputs `args` asked with (`size_fix`)."""
    size = lambda x: len(json.dumps(x, default=str))  # noqa: E731
    if size(out) <= max_bytes:
        return out
    cut: list[str] = []

    def units(node, path=""):
        n = _columnar(node)
        if n is not None:
            if n > 4:
                yield path, node, n
        elif isinstance(node, dict):
            for k, v in node.items():
                yield from units(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list) and len(node) > 4:
            yield path, node, len(node)

    found = list(units(out))  # (path, list or table, rows) as they come
    sized = sum(size(u) for _, u, _ in found)
    frac = 1.0
    for _ in range(60):
        excess = size(out) + 512 - max_bytes  # room for the `truncated` note itself
        if excess <= 0 or not found:
            break
        # the share of rows that would remove the excess if the units held all of it, a little lower each round
        frac = min(frac * 0.9, max(0.0, 1 - excess / max(sized, 1)))
        shrunk = False
        for path, unit, n in found:
            keep = max(4, int(n * frac))
            cols = unit.values() if isinstance(unit, dict) else [unit]
            for col in cols:
                if len(col) > keep:
                    del col[keep:]
                    shrunk = True
            if len(next(iter(cols))) < n:
                cut.append(path)
        sized = sum(size(u) for _, u, _ in found)
        if not shrunk:  # every unit is down to its last 4 rows
            break
    out["truncated"] = {"paths": sorted(set(cut)), "max_bytes": max_bytes,
                        "fix": size_fix(called or str(out.get("command", "<command>")), args)}
    return out


class Timer:
    def __init__(self):
        self.t0 = time.perf_counter()

    @property
    def ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1e3


_lock = threading.Lock()
