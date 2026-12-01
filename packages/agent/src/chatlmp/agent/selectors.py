"""Metric selectors checked against a target's network before any solve (sweeps, tuning, `sens`)."""
from __future__ import annotations

_ADDS = {"bus": "add_bus", "branch": "add_branch", "gen": "add_gen"}


def check_selectors(selectors, target: dict, edits: list) -> None:
    """Every element a metric selector names (`gen.p[my-ccgt]`, `branch.loading[1834]`, `bus.lmp[5001]`) is in the
    target's network or added by one of `edits` (already substituted): a misspelled one is `invalid_input` before any
    solve. An element a scenario's edits remove stays a null metric in that scenario, as documented."""
    from ..pypsa_model import refs
    from .errors import AgentError
    from .frame import _SEL
    from .target import parse_edit, resolve, session_for

    wanted = []
    for sel in selectors:
        m = _SEL.match(sel)
        if m and m.group("key") is not None and m.group("path").split(".")[0] in _ADDS:
            wanted.append((sel, m.group("path").split(".")[0], m.group("key").strip()))
    if not wanted:
        return
    r = resolve(target)
    s = session_for(r)
    if s.net is None:  # a market case: its tables are its own
        return
    ops = [parse_edit(e) for e in edits]
    for sel, kind, key in wanted:
        added = {str(o.get("name")) for o in ops if o.get("op") == _ADDS[kind]}
        numbers = {str(o.get("number")) for o in ops if o.get("op") == "add_bus"}
        if key in added or (kind == "bus" and key in numbers) or _added_pair(kind, key, numbers):
            continue
        try:
            refs.resolve(s.net, kind, int(key) if key.lstrip("-").isdigit() else key)
        except AgentError:
            raise AgentError("invalid_input", f"metric {sel!r}: no {kind} {key!r} in this network, and no edit adds it",
                             "an element is its name (`key` in results), a bus its number, a branch or unit its case "
                             f"row (`chatlmp cases show {r.case_id} --elements {kind} --query {key}`)") from None


def _added_pair(kind: str, key: str, numbers: set[str]) -> bool:
    """A branch named from-to[-ckt] at a bus an edit adds."""
    parts = key.split("-")
    return kind == "branch" and len(parts) >= 2 and (parts[0] in numbers or parts[1] in numbers)
