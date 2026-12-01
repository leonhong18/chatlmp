"""Transformer banks sized to what they serve, by a stated rule.

OpenStreetMap shows a station's voltage levels, not its transformers. The core's region builder puts one bank of the
typical size for the voltage pair between adjacent levels (`chatlmp.model.typical.BANKS`: 100 MVA for 138/69 and
115/69 kV, 600 MVA for 345/138 kV, ...), and two where the low side has three or more circuits. A station whose low side
gathers many circuits or a large plant then pushes far more through that bank than one unit carries.

`size` raises each station's bank count for a voltage pair to what its low side needs, never lowering the core's:

    need  = SHARE × (sum of the ratings of the line circuits at the low-side bus)
          + (the generating capacity at the low-side bus and at every level below it in the same station)
    banks = max(the core's banks, min(MAX_BANKS, ceil(need / the pair's bank MVA)))

with SHARE = 0.5 (a station's transformation carries about half of its low-side circuits' combined rating: the rest
passes through on the low-side network) and MAX_BANKS = 4 per voltage pair. These are chosen typical values, not data.
Identical parallel banks are modelled as one equivalent: each of the pair's existing rows gets its ratings times
banks/old and its R and X times old/banks, so the case keeps its rows (`to_case`'s rows are the network's, in order).
A large plant that OpenStreetMap ties at a low voltage may still exceed four banks: the cap keeps the rule within what a
station holds, and the overload stays visible rather than hidden.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from chatlmp.model.case import BASE_KV, BR_R, BR_STATUS, BR_X, GEN_BUS, GEN_STATUS, PMAX, RATE_A, RATE_B, RATE_C, Case

SHARE = 0.5
MAX_BANKS = 4
RULE = (f"banks per voltage pair at a station = max(the core's, min({MAX_BANKS}, ceil(({SHARE:g} × the low-side bus's line "
        "circuit ratings + the generating capacity at and below it) / the pair's typical bank MVA))); parallel banks as one "
        "equivalent branch (ratings × n, R and X ÷ n)")


def size(case: Case) -> dict:
    """Resizes `case`'s transformer banks in place by `RULE` and records it in `case.meta["transformers"]`. Returns the
    report: pairs seen, pairs raised, banks before and after, by voltage pair."""
    kind = np.asarray(case.branch_kind, dtype=object)
    f, t = case.f, case.t
    xf = np.flatnonzero(kind == "transformer")
    lines = np.flatnonzero(kind == "line")
    on = case.branch[:, BR_STATUS] > 0
    # the low side's line circuits: their combined rating at each bus
    line_mva = np.zeros(case.nb)
    np.add.at(line_mva, f[lines][on[lines]], case.branch[lines[on[lines]], RATE_A])
    np.add.at(line_mva, t[lines][on[lines]], case.branch[lines[on[lines]], RATE_A])
    # generating capacity at each bus, then carried down to up: a bank serves the levels below its low side too
    gen_mva = np.zeros(case.nb)
    if case.ng:
        live = case.gen[:, GEN_STATUS] > 0
        np.add.at(gen_mva, case.bus_idx_array(case.gen[:, GEN_BUS])[live], case.gen[live, PMAX])
    groups: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i in xf:
        hi, lo = (int(f[i]), int(t[i])) if case.bus[f[i], BASE_KV] >= case.bus[t[i], BASE_KV] else (int(t[i]), int(f[i]))
        groups[(hi, lo)].append(int(i))
    below = defaultdict(list)  # a bus → the low-side buses of the banks it feeds
    for hi, lo in groups:
        below[hi].append(lo)
    gen_at_and_below: dict[int, float] = {}

    def served(b: int, seen=()) -> float:
        if b in gen_at_and_below:
            return gen_at_and_below[b]
        v = float(gen_mva[b]) + sum(served(c, seen + (b,)) for c in below.get(b, ()) if c not in seen)
        gen_at_and_below[b] = v
        return v

    by_pair: dict[str, dict] = defaultdict(lambda: {"stations": 0, "raised": 0, "banks_before": 0, "banks_after": 0})
    raised = 0
    for (hi, lo), rows in groups.items():
        old = len(rows)
        bank = float(case.branch[rows[0], RATE_A]) or 1.0
        need = SHARE * float(line_mva[lo]) + served(lo)
        new = max(old, min(MAX_BANKS, math.ceil(need / bank)))
        key = f"{case.bus[hi, BASE_KV]:g}/{case.bus[lo, BASE_KV]:g}"
        p = by_pair[key]
        p["stations"] += 1
        p["banks_before"] += old
        p["banks_after"] += new
        if new > old:
            k = new / old
            case.branch[rows, RATE_A] *= k
            case.branch[rows, RATE_B] *= k
            case.branch[rows, RATE_C] *= k
            case.branch[rows, BR_R] /= k
            case.branch[rows, BR_X] /= k
            p["raised"] += 1
            raised += 1
    rep = {"rule": RULE, "pairs": len(groups), "raised": raised,
           "banks_before": int(sum(len(r) for r in groups.values())), "banks_after": int(sum(v["banks_after"] for v in by_pair.values())),
           "by_pair": {k: dict(v) for k, v in sorted(by_pair.items(), key=lambda kv: -kv[1]["stations"])}}
    case.meta["transformers"] = {"rule": RULE, "raised": raised, "banks_before": rep["banks_before"], "banks_after": rep["banks_after"]}
    return rep


__all__ = ["MAX_BANKS", "RULE", "SHARE", "size"]
