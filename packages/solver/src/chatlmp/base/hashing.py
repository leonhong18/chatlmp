"""Content addresses: canonical JSON, the engine fingerprint, case and topology fingerprints."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import numpy as np

SCHEMA_VERSION = 2  # 2: results carry case rows and component names (docs/agents.md, "Versioning")
# How case fingerprints are made: "network-1" is the pypsa Network's (this release); snapshots stored before it carry
# no scheme and the array fingerprint, so they no longer match any case (agent/target.py says why)
FP_SCHEME = "network-1"


def _default(o):
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Path):
        return str(o)
    raise TypeError(f"not JSON-serializable: {type(o).__name__}")


def canonical(obj) -> str:
    """Sorted keys, no whitespace: the same value always gives the same bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default, allow_nan=True)


def digest(obj, n: int = 12) -> str:
    return hashlib.sha256(canonical(obj).encode()).hexdigest()[:n]


@lru_cache(maxsize=1)
def engine_fingerprint() -> str:
    """A hash of the engine's source (every module of the chatlmp package, then each loaded plug-in's sources,
    `plugins.roots()`): any code change misses the cache. The package is one namespace over several distributions
    (docs/architecture.md, "Components"): every portion on `chatlmp.__path__` is walked, each file named by its path
    within its portion, so a checkout (one folder per component) and a wheel install (one merged folder) hash alike."""
    import chatlmp

    from .. import plugins

    roots = sorted({Path(p).resolve() for p in chatlmp.__path__})
    h = hashlib.sha256()
    for rel, p in sorted((p.relative_to(r), p) for r in roots for p in r.rglob("*.py")):
        h.update(str(rel).encode())
        h.update(p.read_bytes())
    for extra in plugins.roots():
        if any(extra == r or r in extra.parents for r in roots):
            continue  # already hashed (an in-tree plug-in)
        files = [extra] if extra.is_file() else sorted(extra.rglob("*.py"))
        for p in files:
            h.update(f"{extra.name}/{p.relative_to(extra.parent if extra.is_file() else extra)}".encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:12]


SOLVER_LIBS = ("numpy", "scipy", "highspy", "pypsa", "linopy", "pandas")


@lru_cache(maxsize=1)
def library_versions() -> dict:
    """The installed versions of the libraries a solve's numbers depend on (read from package metadata: nothing is
    imported). A degenerate LP's dispatch among tied units can move with the solver, so an upgrade is a new run."""
    from importlib.metadata import PackageNotFoundError, version

    out = {}
    for name in SOLVER_LIBS:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = None
    return out


def case_fingerprint(case) -> str:
    """A grid case's fingerprint is its Network's (`cases.network_fingerprint`: the static frames and
    `n.meta["gs"]`, so the contingency list, monitored set, cost models and nameplate count): for the registry's own
    objects (the provider's arrays and the view a session starts from) the registered Network's, for any other Case
    (a copy that kept a provider's id, a case built in memory) the Network its own arrays build. A PTDF-form market case, which has
    no Network, hashes its id, tables and the metadata solves read. A rebuilt or re-imported case gets a new
    fingerprint. Kept on the case object itself."""
    fp = getattr(case, "_agent_fp", None)
    if fp is None and case.meta.get("kind") != "market":
        from ..cases import get_provider, load_case, load_view, network_fingerprint

        try:
            get_provider(case.id)
            registered = case is load_case(case.id) or case is load_view(case.id).case
        except KeyError:
            registered = False
        if registered:
            fp = network_fingerprint(case.id)
        else:  # a case built in memory, or a copy that kept a provider's id: the Network its own arrays make
            from ..pypsa_model.build import network_from_case
            from ..pypsa_model.fingerprint import network_fingerprint as of_network

            fp = of_network(network_from_case(case))
        case._agent_fp = fp
    if fp is None:
        h = hashlib.sha256(case.id.encode())
        for a in (case.bus, case.gen, case.branch, case.gencost):
            if a is not None:
                h.update(np.ascontiguousarray(a, dtype=float).tobytes())
        m = case.meta
        h.update(canonical({"ctg": [[c.name, list(c.branches), list(c.gens)] for c in (m.get("contingencies") or [])],
                            "mon": _monitor(m.get("monitor")),
                            "costs": {k: np.asarray(v, dtype=float) for k, v in (m.get("cost_models") or {}).items()},
                            "nameplate": m.get("pmax_nameplate"), "costs_default": m.get("costs")}).encode())
        fp = h.hexdigest()[:12]
        case._agent_fp = fp
    return fp


def _monitor(mon):
    if mon is None:
        return None
    return {"branches": np.flatnonzero(mon.branches), "buses": np.flatnonzero(mon.buses), "vmin": mon.vmin,
            "vmax": mon.vmax, "interfaces": [{"name": i["name"], "branches": np.asarray(i["branches"]),
                                              "weights": np.asarray(i["weights"]), "rating": i.get("rating")}
                                             for i in mon.interfaces]}


def topology_hash(branch_on: np.ndarray, gen_on: np.ndarray) -> str:
    h = hashlib.sha256(np.packbits(np.asarray(branch_on, bool)).tobytes())
    h.update(np.packbits(np.asarray(gen_on, bool)).tobytes())
    return h.hexdigest()[:12]


@lru_cache(maxsize=1)
def tool_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:  # the solver's: every component installs it, and they all share one version
        return version("chatlmp-solver")
    except PackageNotFoundError:  # pragma: no cover - running from a bare checkout
        return "0.0.0"
