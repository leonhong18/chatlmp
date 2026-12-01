"""Plug-ins: packages that add cases, tools, commands, API routes, inputs and the rest to the core (docs/extending.md,
"Plug-ins").

A plug-in is a module with a `PLUGIN` attribute, a `Plugin`. The core finds plug-ins through the `chatlmp.plugins`
entry-point group of every installed distribution:

    [project.entry-points."chatlmp.plugins"]
    pjm = "chatlmp_pjm.plugin"            # the module's PLUGIN; "module:NAME" names another attribute

`CHATLMP_PLUGINS` replaces discovery with an explicit, comma-separated list of such modules (`a.plugin,b.plugin`);
set and empty, it loads none (the public core alone, as the tests' public subset and the public smoke run).

Several plug-ins load together, in one order whatever the order of discovery or of the list: a plug-in comes after
every plug-in it `requires`, and plug-ins that do not depend on each other come in name order. A missing requirement,
a cycle, two plug-ins with one name, or two owners for one case id, command, tool (id or key), route, input, feature
or session kind stops the start with a `PluginError` that names both: nothing is silently overwritten.

Every member of a `Plugin` is optional and lazy: a collection is given as a list or as a function of no arguments
that returns one (called on the registry's first use, so a plug-in's module stays cheap to import), and a hook is a
function. The registries apply plug-ins on their own first use (`cases.providers()`, `tools.tools()`, the command
registry, ...), each item recorded with its owner, which `chatlmp doctor` and `chatlmp commands` report.
"""
from __future__ import annotations

import contextvars
import heapq
import importlib
import os
import sys
import threading
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config  # noqa: F401  (the settings file fills unset variables, CHATLMP_PLUGINS among them)

GROUP = "chatlmp.plugins"
ENV = "CHATLMP_PLUGINS"
CORE = "core"  # the owner of everything the core itself registers


class PluginError(RuntimeError):
    """A plug-in set that cannot start: what is wrong, naming the plug-ins involved, and what to do."""

    def __init__(self, message: str, fix: str | None = None):
        super().__init__(message)
        self.message = message
        self.fix = fix or (f"install or remove the plug-ins named, or set {ENV} to the plug-in modules to load "
                           f"(comma-separated; empty for none): docs/extending.md \"Plug-ins\"")


@dataclass(frozen=True)
class LabRow:
    """One approximation-lab row: `fn(*args)` returns the row (or rows); `order` places it among the core's rows."""

    id: str
    fn: Callable
    args: tuple = ()
    order: float = 1000.0


@dataclass(frozen=True)
class State:
    """Where a plug-in keeps state under the data directory, for an e2e sandbox (tests/e2e/sandbox.py `make`): the
    top-level directories a fresh sandbox starts empty (`fresh`), the entries below them it clones all the same
    (`keep`: inputs, not state), and for each store of its own the variable that names it and its place in a sandbox's
    data directory (`env`). The store's current path is an `agent_info` key, so the e2e guard checks it."""

    fresh: tuple[str, ...] = ()
    keep: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)


CORE_STATE = State(fresh=("uploads", "runs"))  # the uploads and the agents' runs (the agent store: CHATLMP_AGENT_DATA)


@dataclass
class Plugin:
    """What a plug-in adds. Collections are lists or functions returning one; hooks are functions."""

    name: str
    title: str = ""
    requires: tuple[str, ...] = ()  # names of plug-ins that must load first (a seams package needs both markets)
    # the command that prints its own guide, as CLI words after the command name (`markets guide --market <id>`), or a
    # page to read (a URL, or a path ending .md in its source repository): the core's `guide` points at it; default:
    # an op of its own named `<word>.guide`, when it has one
    guide: str = ""
    # module prefixes whose registrations are this plug-in's even outside its own loading (a command module imported
    # directly first); default: the top-level package of the plug-in's module
    packages: tuple[str, ...] = ()
    cases: Any = ()  # case providers (cases.CaseProvider)
    tools: Any = ()  # tools.Tool, their session routers included
    commands: Any = ()  # modules (dotted names) that register agent Ops when imported
    routers: Any = ()  # FastAPI routers mounted on the app (paths are absolute)
    startup: Callable[[], None] | None = None  # run once when the API app is built
    needs: Any = ()  # inputs.Need: the inputs its features read (doctor's `inputs`)
    features: Any = field(default_factory=dict)  # feature id -> title (doctor's `features`)
    built: Any = field(default_factory=dict)  # feature id -> () -> bool: ready once its build output exists
    session_kinds: Any = field(default_factory=dict)  # case meta["kind"] -> fn(session): sets up a non-grid session
    network_payload: Callable[[Any], dict | None] | None = None  # (session) -> extra keys of the network payload
    result_payload: Callable[[Any, dict], dict | None] | None = None  # (session, out) -> the payload, or None
    # (case, report, placed) -> how it placed the buses, or None; runs on every import, before the schematic
    placement: Callable[[Any, Any, bool], str | None] | None = None
    guarded_gets: Any = ()  # GET paths that start work: the API guard checks their Origin like a state change
    agent_info: Callable[[], dict] | None = None  # extra keys of GET /api/agent (where it keeps its own state)
    state: State | None = None  # its state under the data directory, for an e2e sandbox (State)
    fingerprint_roots: Any = None  # directories whose *.py hash into the engine fingerprint; default: its package's
    lab_rows: Callable[[bool], Iterable[LabRow]] | None = None  # (quick) -> its approximation-lab rows
    # where `python -m chatlmp.lab` writes those rows (a JSON file, its Markdown page beside it): each owner's rows go
    # to its own file, never the core's; without one, the lab measures them and says it wrote them nowhere
    lab_results: Path | None = None
    hourly_inputs: Any = ()  # Time series inputs providers (timeseries/provider.HourlyInputs), by `id`
    # set by discovery
    module: str = ""
    source: str = ""  # "entry point" or ENV
    version: str | None = None

    def owns(self, module: str) -> bool:
        return any(module == p or module.startswith(p + ".") for p in self.prefixes())

    def prefixes(self) -> tuple[str, ...]:
        return self.packages or ((self.module.split(".")[0],) if self.module else ())


# ---- discovery -------------------------------------------------------------------------------------------
_LOCK = threading.RLock()
_LOADED: list[Plugin] | None = None
_ERROR: PluginError | None = None
_DISCOVERING = threading.local()  # a plug-in module that registers something on import sees no plug-ins yet
_IMPORTING = threading.local()  # `mod`: the plug-in module discovery is importing (its registrations are its own)
_PENDING = "\0importing "  # the owner of what a plug-in module registers while imported, until its PLUGIN is read


def specs() -> list[tuple[str, str, str | None]]:
    """(module spec, where it came from, distribution version) of each plug-in to load: CHATLMP_PLUGINS when set,
    else the entry points, in name order."""
    raw = os.environ.get(ENV)
    if raw is not None:
        return [(s.strip(), ENV, None) for s in raw.split(",") if s.strip()]
    from importlib.metadata import entry_points

    out = []
    for ep in sorted(entry_points(group=GROUP), key=lambda e: (e.name, e.value)):
        dist = getattr(ep, "dist", None)
        out.append((ep.value, f"entry point {ep.name!r}", getattr(dist, "version", None)))
    return list(dict.fromkeys(out))  # one distribution seen twice on sys.path


def _load_spec(spec: str, source: str, version: str | None) -> Plugin:
    mod, _, attr = spec.partition(":")
    mod = mod.strip()
    outer = getattr(_IMPORTING, "mod", None)
    _IMPORTING.mod = mod  # what the module registers while it is imported is this plug-in's (`owner`)
    try:
        m = importlib.import_module(mod)
    except PluginError:
        raise  # a second owner of something it registered: the clash itself, naming both
    except Exception as e:
        raise PluginError(f"plug-in module {mod!r} ({source}) cannot be imported: {type(e).__name__}: {e}") from e
    finally:
        _IMPORTING.mod = outer
    obj = m
    for part in (attr.strip() or "PLUGIN").split("."):
        obj = getattr(obj, part, None)
    if not isinstance(obj, Plugin):
        raise PluginError(f"plug-in module {mod!r} ({source}) has no `{attr.strip() or 'PLUGIN'}` Plugin "
                          f"(chatlmp.plugins.Plugin)")
    obj.module, obj.source, obj.version = m.__name__, source, version
    Claims.rename(_PENDING + mod, obj.name)
    return obj


def order(found: list[Plugin]) -> list[Plugin]:
    """The load order: each plug-in after the ones it requires, independent ones in name order. Refuses two plug-ins
    with one name, a requirement that is not loaded, and a cycle."""
    by: dict[str, Plugin] = {}
    for p in found:
        if p.name in by and by[p.name] is not p:
            raise PluginError(f"two plug-ins are named {p.name!r}: {by[p.name].module} ({by[p.name].source}) and "
                              f"{p.module} ({p.source})")
        by[p.name] = p
    for p in by.values():
        for r in p.requires:
            if r not in by:
                raise PluginError(f"plug-in {p.name!r} ({p.module}) requires plug-in {r!r}, which is not loaded",
                                  f"install the {r!r} plug-in, or add its module to {ENV} (docs/extending.md "
                                  "\"Plug-ins\")")
    waiting = {n: set(p.requires) for n, p in by.items()}
    ready = [n for n, req in waiting.items() if not req]
    heapq.heapify(ready)
    out: list[Plugin] = []
    while ready:
        n = heapq.heappop(ready)
        out.append(by[n])
        for m, req in waiting.items():
            if n in req:
                req.discard(n)
                if not req:
                    heapq.heappush(ready, m)
    if len(out) < len(by):
        stuck = sorted(set(by) - {p.name for p in out})
        raise PluginError(f"plug-ins {', '.join(map(repr, stuck))} require each other in a cycle")
    return out


def discover() -> list[Plugin]:
    """Import every plug-in to load and order them (no registry is touched)."""
    seen: dict[str, Plugin] = {}
    for spec, source, version in specs():
        p = _load_spec(spec, source, version)
        seen.setdefault(f"{p.module}:{id(p)}", p)  # one module listed twice is one plug-in
    return order(list(seen.values()))


def loaded() -> list[Plugin]:
    """The plug-ins of this process, in load order (discovered once; a failure is raised again on every call)."""
    global _LOADED, _ERROR
    if _LOADED is not None:
        return _LOADED
    with _LOCK:
        if _ERROR is not None:
            raise _ERROR
        if getattr(_DISCOVERING, "on", False):
            return []
        if _LOADED is None:
            _DISCOVERING.on = True
            try:
                _LOADED = discover()
            except PluginError as e:
                _ERROR = e
                raise
            finally:
                _DISCOVERING.on = False
    return _LOADED


def reset() -> None:
    """Forget the discovered plug-ins (tests). Registries keep what they already registered."""
    global _LOADED, _ERROR
    with _LOCK:
        _LOADED, _ERROR = None, None
        _MERGED.clear()


def names() -> list[str]:
    return [p.name for p in loaded()]


def summary() -> list[dict]:
    """The loaded plug-ins, for doctor."""
    return [{"name": p.name, "title": p.title or p.name, "module": p.module, "source": p.source,
             "version": p.version, "requires": list(p.requires)} for p in loaded()]


# ---- members ---------------------------------------------------------------------------------------------
def resolve(plugin: Plugin, member: str):
    """A member's value: a collection given as a function is called (once per use)."""
    value = getattr(plugin, member)
    if callable(value) and not isinstance(value, (list, tuple, dict, Mapping)):
        try:
            value = value()
        except PluginError:
            raise
        except Exception as e:
            raise PluginError(f"plug-in {plugin.name!r} ({plugin.module}) failed to give its {member}: "
                              f"{type(e).__name__}: {e}") from e
    return value


def contributions(member: str) -> Iterator[tuple[Plugin, Any]]:
    """(plug-in, value) for each loaded plug-in that sets `member`, in load order; collections resolved."""
    for p in loaded():
        if getattr(p, member) is None:
            continue
        value = resolve(p, member)
        if value:
            yield p, value


def hooks(member: str) -> list[tuple[Plugin, Callable]]:
    """(plug-in, function) for a hook member (`network_payload`, `placement`, ...), in load order."""
    return [(p, getattr(p, member)) for p in loaded() if getattr(p, member) is not None]


_MERGED: dict[str, tuple[dict, dict]] = {}


def merged(member: str, what: str, core: Mapping | None = None) -> tuple[dict, dict]:
    """A mapping member merged over the core's and every plug-in's, as (key -> value, key -> owner); two owners of
    one key refuse. Cached per process (a member's core mapping is the same on every call)."""
    hit = _MERGED.get(member)
    if hit is not None:
        return hit
    with _LOCK:
        claims = Claims(what)
        values: dict = {}
        for k, v in (core or {}).items():
            claims.claim(k, CORE)
            values[k] = v
        for p, m in contributions(member):
            for k, v in dict(m).items():
                claims.claim(k, p.name)
                values[k] = v
        out = (values, claims.owners)
        _MERGED[member] = out
        return out


# ---- owners ----------------------------------------------------------------------------------------------
_ACTING: contextvars.ContextVar[Plugin | None] = contextvars.ContextVar("chatlmp_plugin", default=None)


@contextmanager
def acting(plugin: Plugin):
    """Registrations inside are `plugin`'s."""
    token = _ACTING.set(plugin)
    try:
        yield plugin
    finally:
        _ACTING.reset(token)


def caller(depth: int = 1) -> str | None:
    """The module of the code that called the function calling this: a registry's `register` passes it to `owner` as
    who registers (a provider's or tool's class may well be the core's when a plug-in registers it)."""
    return sys._getframe(depth + 1).f_globals.get("__name__")


def _core_module(module: str) -> bool:
    return module == "chatlmp" or module.startswith("chatlmp.")


def owner(module: str | None = None) -> str:
    """Who is registering: the plug-in being applied; else, while discovery imports a plug-in's module, that plug-in
    (unless the registering code is the core's own, first imported on the way); else the plug-in that owns `module`
    (the registering code's, `caller`), else the core. Without this a plug-in module that registers on import, when
    no plug-in is loaded yet, was the core, and its case, command or tool escaped the second-owner check."""
    p = _ACTING.get()
    if p is not None:
        return p.name
    core = bool(module) and _core_module(module)
    importing = getattr(_IMPORTING, "mod", None)
    if importing is not None:
        return CORE if core else _PENDING + importing
    if module and not core:
        try:
            for q in loaded():
                if q.owns(module):
                    return q.name
        except PluginError:
            pass  # reported by whoever loads the plug-ins
    return CORE


class Claims:
    """The owner of each key of one kind (case, command, tool, route, ...): a second owner of a key is refused."""

    _ALL: "weakref.WeakSet[Claims]" = weakref.WeakSet()

    def __init__(self, what: str):
        self.what = what
        self.owners: dict = {}
        self._lock = threading.Lock()
        Claims._ALL.add(self)

    @classmethod
    def rename(cls, old: str, new: str) -> None:
        """Every key `old` owns, in every registry, owned by `new` (a plug-in module's import-time registrations, once
        its `Plugin` and so its name is known)."""
        for c in list(cls._ALL):
            with c._lock:
                for k, who in c.owners.items():
                    if who == old:
                        c.owners[k] = new

    def claim(self, key, who: str) -> None:
        with self._lock:
            prev = self.owners.get(key)
            if prev is not None and prev != who:
                raise PluginError(f"{self.what} {key!r} is registered by both {_label(prev)} and {_label(who)}",
                                  "two plug-ins cannot register the same one: remove one of them, or set "
                                  f"{ENV} to the plug-ins to load (docs/extending.md \"Plug-ins\")")
            self.owners[key] = who

    def release(self, key) -> None:
        with self._lock:
            self.owners.pop(key, None)

    def owner(self, key) -> str:
        return self.owners.get(key, CORE)


def _label(who: str) -> str:
    if who == CORE:
        return "the core"
    if who.startswith(_PENDING):
        return f"plug-in module {who[len(_PENDING):]!r}"
    return f"plug-in {who!r}"


class Once:
    """Applies one member of every loaded plug-in to a registry, once per process, on the registry's first use.
    A failure is raised again on every later use; a re-entrant call (a registration that reads the registry) sees
    the registry as it stands."""

    def __init__(self, member: str, apply: Callable[[Plugin, Any], None]):
        self.member, self.apply = member, apply
        self._done = False
        self._error: PluginError | None = None
        self._lock = threading.RLock()
        self._local = threading.local()

    def __call__(self) -> None:
        if self._done and self._error is None:
            return
        with self._lock:
            if self._error is not None:
                raise self._error
            if self._done or getattr(self._local, "on", False):
                return
            self._local.on = True
            try:
                for p, value in contributions(self.member):
                    with acting(p):
                        self.apply(p, value)
            except PluginError as e:
                self._error = e
                raise
            except Exception as e:
                self._error = PluginError(f"applying the plug-ins' {self.member} failed: {type(e).__name__}: {e}")
                raise self._error from e
            finally:
                self._local.on = False
            self._done = True


def validate() -> None:
    """Apply the registries a surface's start needs and that refuse a second owner (cases, inputs and features,
    session kinds), so a conflict stops the start instead of the first command that reads one: the CLI and MCP call
    it when the command registry loads, the API when its app is built (which also checks tools and routes). Free with
    no plug-ins."""
    if not loaded():
        return
    from . import cases, inputs

    cases._plug()  # after the core's built-ins, which the package registers on import
    inputs.needs()
    merged("session_kinds", "session kind")


def stores() -> dict[str, str]:
    """Where this process keeps state, by name: the data directory, the agent store and each plug-in's own stores
    (`agent_info`). GET /api/agent reports them; the e2e sandbox guard refuses servers that keep any in shared data."""
    from .base.store import agent_root

    out = {"data": str(config.DATA), "agent_data": str(agent_root())}
    for _, fn in hooks("agent_info"):
        out.update({k: str(v) for k, v in (fn() or {}).items()})
    return out


def layout() -> dict:
    """The core's and every loaded plug-in's `State`, merged: what a fresh e2e sandbox starts empty, what it keeps,
    and the variables that point each plug-in store into it (GET /api/agent's `sandbox`)."""
    states = [CORE_STATE, *(p.state for p in loaded() if p.state is not None)]
    out: dict = {"fresh": [], "keep": [], "env": {}}
    for st in states:
        out["fresh"] += [f for f in st.fresh if f not in out["fresh"]]
        out["keep"] += [k for k in st.keep if k not in out["keep"]]
        out["env"].update(st.env)
    return out


def roots() -> list[Path]:
    """The extra sources the engine fingerprint hashes (directories of *.py, or single files): each plug-in's, by
    default its top-level package's directory."""
    out: list[Path] = []
    for p in loaded():
        rs = resolve(p, "fingerprint_roots") if p.fingerprint_roots is not None else None
        if rs is None:  # its top-level package's directory (or the module's own file, for a lone module)
            top = importlib.import_module(p.prefixes()[0]) if p.prefixes() else None
            f = getattr(top, "__file__", None)
            rs = [] if f is None else [Path(f).parent if hasattr(top, "__path__") else Path(f)]
        for r in rs:
            r = Path(r).resolve()
            if r not in out:
                out.append(r)
    return out
