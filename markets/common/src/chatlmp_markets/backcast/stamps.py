"""Stamps: what a stored back-cast row was computed from.

Every stored row carries a `stamp`: a hash of the engine's source files, the variant's options and the inputs the
variant reads. A row whose stamp is not the current one is treated as missing, so a change to the clearing reaches the
scoreboard on its next run.

The encoding is fixed, so a market that moves onto this harness without moving files keeps its stamps:
- the engine hash is SHA-256 over, for each source file in order, its name (as given) and then its bytes, cut to 12
  hex characters;
- the stamp is SHA-256 over the sorted-key JSON of `{"engine": ..., "options": ..., **inputs}`, cut to 16;
- options are a dataclass (or a mapping) whose set-valued fields are sorted.

**What a stamp covers.** Everything a stored row depends on must reach its stamp, or a corrected rule keeps old scores
current. A hand-kept list of engine files drifts (a market's rung reaches 21 to 35 modules, and hand-kept lists named
2 to 5 of them), so two helpers derive it:
- `module_sources(*modules, within=...)`: every module file the given modules reach by import, read statically and
  transitively (function-level imports included), inside the named top-level packages;
- `package_data(package, folder, pattern)`: a package's data files, such as its `params/*.csv` parameter tables.
A model hashes their union as its engine sources (`E2Model.engine_sources` does). What a variant reads per day (its
input files, by content) stays in `inputs_key`.
"""
from __future__ import annotations

import ast
import dataclasses
import datetime as dt
import hashlib
import importlib.util
import json
import sys
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

ENGINE_HASH_LEN = 12
STAMP_LEN = 16


def canonical(value: Any) -> Any:
    """`value` as plain JSON data: a dataclass or mapping becomes a dict, a set a sorted list, a tuple a list, a day
    or an instant its ISO text and a path its text. Other values are left as they are."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: canonical(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        items = [canonical(v) for v in value]
        try:
            return sorted(items)
        except TypeError:  # mixed kinds: a stable order by their JSON text
            return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, default=str))
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


@lru_cache(maxsize=256)
def _file_hash(path: str, size: int, mtime_ns: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:ENGINE_HASH_LEN]


def content_hash(path: str | Path) -> str | None:
    """A file's content hash (12 hex), cached by size and modification time; None when the file does not exist. An
    input a variant reads (a flags file, a plan) goes into the stamp this way."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return None
    return _file_hash(str(p), st.st_size, st.st_mtime_ns)


def source_hash(sources: Mapping[str, str | Path] | Iterable[str | Path], root: str | Path | None = None) -> str:
    """The engine hash over source files. `sources` maps the name that is hashed to the file (a package may hash the
    names relative to its back-cast folder, such as "../engine/clear.py"), or lists files, which are named relative to
    `root` (when given) or as given. A missing file raises FileNotFoundError: a stamp must never quietly skip the
    engine."""
    if isinstance(sources, Mapping):
        items = [(str(k), Path(v)) for k, v in sources.items()]
    else:
        base = Path(root) if root is not None else None
        items = []
        for s in sources:
            p = Path(s)
            full = base / p if base is not None and not p.is_absolute() else p
            items.append((str(s), full))
    if not items:
        raise ValueError("source_hash: no engine source files")
    h = hashlib.sha256()
    for name, p in items:
        h.update(name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:ENGINE_HASH_LEN]


def _top_roots(top: str) -> tuple[Path, ...]:
    """The folders of a top-level package (or the file of a top-level module), found without importing it: one folder
    for a regular package, every portion of a namespace package (the core's `chatlmp` spans its components' folders),
    none for a built-in or extension module."""
    mod = sys.modules.get(top)
    path = getattr(mod, "__file__", None) if mod is not None else None
    if path is None:
        locations = list(getattr(mod, "__path__", None) or ()) if mod is not None else []
        if not locations:
            try:
                spec = importlib.util.find_spec(top)
            except (ImportError, ValueError):
                return ()
            if spec is None:
                return ()
            if not spec.submodule_search_locations:
                path = spec.origin
                if path is None or not str(path).endswith(".py"):
                    return ()  # a built-in or extension module: nothing to hash
                return (Path(path).resolve(),)
            locations = list(spec.submodule_search_locations)
        return tuple(dict.fromkeys(Path(p).resolve() for p in locations))
    p = Path(path).resolve()
    return (p.parent if p.name == "__init__.py" else p,)


def _top_root(top: str) -> Path | None:
    """The first of `_top_roots` (a regular package's only folder), or None."""
    roots = _top_roots(top)
    return roots[0] if roots else None


def _module_file(dotted: str, roots: dict[str, tuple[Path, ...]]) -> Path | None:
    """The source file of a dotted module name inside one of `roots`' packages, or None (outside them, or no file)."""
    parts = dotted.split(".")
    for root in roots.get(parts[0], ()):
        if root.is_file():  # a top-level module
            if len(parts) == 1:
                return root
            continue
        base = root.joinpath(*parts[1:])
        for c in (base.with_suffix(".py"), base / "__init__.py"):
            if c.is_file():
                return c
    return None


@lru_cache(maxsize=4096)
def _imports(path: str, size: int, mtime_ns: int) -> tuple[tuple[int, str, tuple[str, ...]], ...]:
    """(level, module, names) of every import statement in a file, function-level ones included."""
    tree = ast.parse(Path(path).read_bytes(), filename=path)
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [(0, a.name, ()) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            out.append((n.level, n.module or "", tuple(a.name for a in n.names)))
    return tuple(out)


def module_sources(*modules: str, within: Iterable[str] | None = None) -> dict[str, Path]:
    """Every source file the dotted `modules` reach by import, statically and transitively, inside `within`, as
    {"<package>/<path inside it>": file}, sorted by name. `within` names packages or dotted subpackages ("chatlmp.engine"
    follows that subpackage of the core and nothing else of it); default: the modules' own top-level packages. The
    given modules are always included.

    `from pkg import name` reaches the submodule `pkg.name` where there is one, and `pkg/__init__.py` only for names
    that are not submodules; a package's `__init__` is otherwise not followed, so one module does not pull in its whole
    package. Imports are read from the files on disk, never executed: what the next process will load is what is
    hashed. A name `modules` gives that has no source file is skipped (a class defined in an interactive session),
    never guessed."""
    tops = {m.split(".")[0] for m in modules}
    prefixes = {*(within if within is not None else tops), *modules}
    roots = {t: _top_roots(t) for t in {*tops, *(p.split(".")[0] for p in prefixes)}}
    names: dict[Path, str] = {}

    def allowed(dotted: str) -> bool:
        return any(dotted == p or dotted.startswith(p + ".") for p in prefixes)

    def name_of(f: Path, top: str) -> str:
        for root in roots[top]:
            if root.is_file() and root == f:
                return f.name
            if root.is_dir() and root in f.parents:
                return f"{top}/{f.relative_to(root).as_posix()}"
        return f.name

    todo: list[tuple[Path, str, str]] = []
    for m in modules:
        f = _module_file(m, roots)
        if f is not None:
            todo.append((f, m, m.split(".")[0]))
    while todo:
        f, dotted, top = todo.pop()
        f = f.resolve()
        if f in names:
            continue
        names[f] = name_of(f, top)
        st = f.stat()
        package = dotted if f.name == "__init__.py" else dotted.rpartition(".")[0]
        for level, mod, imported in _imports(str(f), st.st_size, st.st_mtime_ns):
            if level:
                base = package.split(".")
                base = base[: len(base) - (level - 1)] if level > 1 else base
                target = ".".join([*base, *([mod] if mod else [])])
            else:
                target = mod
            if not target:
                continue
            subs = [f"{target}.{x}" for x in imported if x != "*" and _module_file(f"{target}.{x}", roots) is not None]
            reach = subs if imported and len(subs) == len(imported) else [*subs, target]
            for t in reach:
                tf = _module_file(t, roots) if allowed(t) else None
                if tf is not None:
                    todo.append((tf, t, t.split(".")[0]))
    return dict(sorted(((n, f) for f, n in names.items()), key=lambda kv: kv[0]))


def package_data(package: str, folder: str = "params", pattern: str = "*.csv") -> dict[str, Path]:
    """A top-level package's data files `<folder>/<pattern>` (not recursive), as {"<package>/<folder>/<file>": file},
    sorted; empty when the package has no such folder. A market's parameter tables are `package_data(pkg)`."""
    root = _top_root(package)
    if root is None or root.is_file() or not (root / folder).is_dir():
        return {}
    return {f"{package}/{folder}/{p.name}": p for p in sorted((root / folder).glob(pattern)) if p.is_file()}


def classifier_key(classifier: Any, day: dt.date) -> dict:
    """An hour classifier as the stamp of one day's rows sees it: every field, with `flagged` cut to the windows that
    touch the day or its neighbours (an interval's local day can be either). Declaring a known-bad day then re-clears
    that day's stored hour classes, and not every day of a history."""
    view = canonical(classifier)
    flagged = getattr(classifier, "flagged", None)
    if isinstance(view, dict) and flagged is not None:
        lo, hi = day - dt.timedelta(days=1), day + dt.timedelta(days=1)
        view["flagged"] = sorted([a.isoformat(), b.isoformat()] for a, b in flagged if a <= hi and b >= lo)
    return view


def stamp(engine: str, options: Any, inputs: Mapping[str, Any] | None = None) -> str:
    """The stamp of rows cleared by `engine` (a `source_hash`) with `options` from `inputs` (a package id, input
    content hashes: anything that, when it changes, should re-clear the rows). Inputs are top-level keys beside
    "engine" and "options" and may not reuse those names."""
    key: dict[str, Any] = {"engine": engine, "options": canonical(options)}
    for k, v in (inputs or {}).items():
        if k in key:
            raise ValueError(f"stamp: input key {k!r} is reserved")
        key[k] = canonical(v)
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=list).encode()).hexdigest()[:STAMP_LEN]


__all__ = ["canonical", "classifier_key", "content_hash", "module_sources", "package_data", "source_hash", "stamp",
           "ENGINE_HASH_LEN", "STAMP_LEN"]
