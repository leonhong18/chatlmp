"""Immutability and field checks shared by every record of the data model.

Every record is a frozen dataclass, and its containers are frozen on construction: a list or tuple becomes a tuple, a
set a frozenset, a dict a `FrozenMap`. So a `Market` handed to the engine cannot change under it, and two equal
records hash alike. `Literal` fields are checked against their allowed values, so a typo fails at the market
package's import, not deep inside a solve.
"""
from __future__ import annotations

import dataclasses
import typing
from collections.abc import Iterator, Mapping
from typing import Any, Literal, get_args, get_origin


class ModelError(ValueError):
    """A record or a market that breaks the data model: what is wrong and where."""


class FrozenMap(Mapping):
    """An immutable, hashable mapping (insertion order kept). Values are frozen as records' fields are."""

    __slots__ = ("_d", "_h")

    def __init__(self, items: Mapping | typing.Iterable[tuple[Any, Any]] = ()):
        d = dict(items.items() if isinstance(items, Mapping) else items)
        object.__setattr__(self, "_d", {k: freeze(v) for k, v in d.items()})
        object.__setattr__(self, "_h", None)

    def __getitem__(self, key):
        return self._d[key]

    def __iter__(self) -> Iterator:
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __hash__(self) -> int:
        if self._h is None:
            object.__setattr__(self, "_h", hash(frozenset(self._d.items())))
        return self._h

    def __eq__(self, other) -> bool:
        return isinstance(other, Mapping) and dict(self._d) == dict(other)

    def __setattr__(self, name, value):
        raise AttributeError("FrozenMap is immutable")

    def __repr__(self) -> str:
        return f"FrozenMap({self._d!r})"

    def __reduce__(self):  # pickle rebuilds it through __init__: the default would call the refusing __setattr__
        return FrozenMap, (dict(self._d),)


def freeze(value: Any) -> Any:
    """`value` with every container replaced by its immutable counterpart (records are left as they are)."""
    if isinstance(value, FrozenMap) or dataclasses.is_dataclass(value):
        return value
    if isinstance(value, Mapping):
        return FrozenMap(value)
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v) for v in value)
    return value


_HINTS: dict[type, dict[str, Any]] = {}


def _hints(cls: type) -> dict[str, Any]:
    h = _HINTS.get(cls)
    if h is None:
        import sys

        h = _HINTS[cls] = typing.get_type_hints(cls, vars(sys.modules[cls.__module__]))
    return h


def _literal_values(hint: Any) -> tuple | None:
    """The allowed values of a `Literal[...]` hint, or of `Literal[...] | None` (None added); else None."""
    if get_origin(hint) is Literal:
        return get_args(hint)
    args = get_args(hint)
    if args and type(None) in args:
        lits = [a for a in args if get_origin(a) is Literal]
        if len(lits) == 1 and len(args) == 2:
            return (*get_args(lits[0]), None)
    return None


def finish(record: Any) -> None:
    """Freeze a record's containers and check its `Literal` fields and non-empty `id`. Records call it from
    `__post_init__`."""
    cls = type(record)
    hints = _hints(cls)
    for f in dataclasses.fields(record):
        v = getattr(record, f.name)
        fv = freeze(v)
        if fv is not v:
            object.__setattr__(record, f.name, fv)
        allowed = _literal_values(hints.get(f.name))
        if allowed is not None and fv not in allowed:
            raise ModelError(f"{cls.__name__}.{f.name} = {fv!r}: must be one of {', '.join(map(repr, allowed))}")
    if "id" in {f.name for f in dataclasses.fields(record)}:
        rid = getattr(record, "id")
        if not isinstance(rid, str) or not rid.strip() or rid != rid.strip():
            raise ModelError(f"{cls.__name__}.id = {rid!r}: must be a non-empty string without surrounding spaces")
