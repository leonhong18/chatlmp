"""What a CAISO node id says: its station, voltage code, kind and, for some, its Balancing Authority.

**Id forms, most specific first** (`parse`). `-APND` marks an aggregate pricing node. The examples are invented ids in
CAISO's forms.

| Form | Example | Station | Kind |
|---|---|---|---|
| aggregate prefix (`AGGREGATE_PREFIX`) on an `-APND` id | `TH_SYN_GEN-APND`, `SLAP_SYN1-APND` | none | `aggregate` |
| BAA prefix with a point | `AZPS_SAGEPEAK500-APND`, `AZPS_TWINBUTTE345_TEPC-APND` | the point | `pnode` |
| a BAA interface (`X.Y`) | `AVA_AVA.SYN-APND` | none | `interface` |
| `POD_` + the standard form | `POD_LARCHM_2_UNIT 4-APND` | the token | `gen` |
| `LNODE` / `GNODE` in a part | `ASPX_LNODEBR2`, `OKPX_GNODE011`, `9OAKS_1_BESS1GNODE`, `AXL_CS_5_LNODE1` | the token before it | `load` / `gen`, no voltage |
| standard | `ALMEND_2_PL1X3`, `0042XY_7_N001`, `HZLN1-1_7_B1` | the token | `pnode` (load or gen by suffix) |
| anything else with `_` | `HOLLYX_NODET` | before the first `_` | `other` |

The `LNODE`/`GNODE` forms are tried before the standard one: `9OAKS_1_BESS1GNODE` is a generator node at `9OAKS`, not
a pnode with a voltage reading. Its digit is kept as `code` but read as no voltage. A token may hold `-` (`HZLN1-1`).
`stations()` leaves every `-APND` id out: an aggregate pricing node is not a station's node, whatever its name's form.

**The voltage digit.** The digit in `TOKEN_d_X` is not documented publicly. A digit table measured on real node ids would
be derived from CAISO's data, so the package ships none: `KV_DIGIT` is empty and, by default, a digit gives no voltage,
which the matcher treats as unknown, never as a contradiction. On your own machine `anchors.kv_digit_table` counts, per
digit, the grid voltages EIA-860 reports for the plants whose owners designate a node (your own files), `digit_map` turns
that count into a table, and `parse(node, kv_digit)` / `stations(nodes, kv_digit)` read voltages from it (`run.match` does
this from its inputs).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

APND = "-APND"
BAA = ("AVA", "AVRN", "AZPS", "BANC", "BCHA", "BHBA", "BPAT", "CISO", "EPE", "GWA", "IPCO", "LADWP", "NEVP", "NWMT", "PACE",
       "PACW", "PGE", "PNM", "PSEI", "SCL", "SRP", "TEPC", "TIDC", "TPWR", "WALC")
AGGREGATE_PREFIX = ("TH", "DLAP", "SLAP", "CLAP", "NLAP", "ELAP", "DGAP", "CGAP", "FRD", "FRU", "IRDR", "IRUR", "RUN", "DC",
                    "INT", "DCA", "DPZ")
# no shipped digit table (module docstring): build one from your own files with `digit_map`
KV_DIGIT: dict[str, tuple[float, ...]] = {}
DIGIT_SHARE = 0.8  # `digit_map` keeps a digit whose most-reported voltage holds at least this share of its plant rows
NAME_KV = (60, 66, 69, 70, 100, 115, 138, 161, 230, 287, 345, 500)
_STD = re.compile(r"^([A-Z0-9][A-Z0-9 ._-]*?)_(\d)_(.+)$")
_HEAD = re.compile(r"^([A-Z0-9][A-Z0-9 ._-]*?)_(\d)$")  # the standard form's token and digit, before an L/GNODE part
_NODE_PART = re.compile(r"(LNODE|GNODE)")
_OTHER = re.compile(r"^([A-Z0-9][A-Z0-9 .-]*?)_(.+)$")
_POINT = re.compile(rf"^(.*?[A-Z.])({'|'.join(str(k) for k in sorted(NAME_KV, reverse=True))})?$")
_LOAD_SUFFIX = re.compile(r"^(LD|LOAD|L\d)")
_BAA = re.compile(rf"^({'|'.join(sorted(BAA, key=len, reverse=True))})_(.+)$")
_TAIL = re.compile(rf"_({'|'.join(sorted(BAA, key=len, reverse=True))})$")


@dataclass(frozen=True)
class NodeName:
    """One parsed node id. `station` is the market's own station name (None: an aggregate or an interface); `code` the voltage
    digit as published; `kvs` what the id says about voltage (`KV_DIGIT`, or a kV written in a BAA point's name); `baa` the
    BAA prefix (a name only: `energy_areas` in the provider is what says a node's BAA)."""

    id: str
    base: str
    station: str | None
    kind: str
    code: str | None = None
    suffix: str = ""
    kvs: tuple[float, ...] = ()
    baa: str | None = None

    @property
    def aggregate(self) -> bool:
        return self.id.endswith(APND) and self.kind in ("aggregate", "interface")


def base_id(node: str) -> str:
    return node[: -len(APND)] if node.endswith(APND) else node


def digit_map(table, share: float = DIGIT_SHARE) -> dict[str, tuple[float, ...]]:
    """A digit table (`KV_DIGIT`'s form) from `anchors.kv_digit_table`'s counts (columns `digit`, `kv`, `rows`): each digit
    whose most-reported grid voltage holds at least `share` of its rows reads as that voltage; any other gives none."""
    out: dict[str, tuple[float, ...]] = {}
    if table is None or len(table) == 0:
        return out
    for digit, g in table.groupby("digit"):
        total = float(g["rows"].sum())
        top = g.sort_values("rows", ascending=False).iloc[0]
        if total > 0 and float(top["rows"]) / total >= share:
            out[str(digit)] = (float(top["kv"]),)
    return out


def parse(node: str, kv_digit: Mapping[str, tuple[float, ...]] | None = None) -> NodeName:
    """`node` as OASIS publishes it (module docstring, table). `kv_digit`: a digit table built from your own files
    (`digit_map`); without one a digit gives no voltage."""
    digits = KV_DIGIT if kv_digit is None else kv_digit
    base = base_id(node.strip())
    head = base.split("_", 1)[0]
    # an aggregate prefix marks an aggregate only on an `-APND` id: OASIS names every aggregate pricing node so, and
    # priced nodes of the forms `INT_GNODE<x>` and `RUN_LNODE<x>` start with one
    if (head in AGGREGATE_PREFIX or base in AGGREGATE_PREFIX) and node.strip().endswith(APND):
        return NodeName(node, base, None, "aggregate")
    m = _BAA.match(base)
    if m:
        return _baa_point(node, base, m.group(1), m.group(2))
    rest = base[4:] if base.startswith("POD_") else base
    pod = rest is not base
    named = _node_part(node, base, rest)
    if named is not None:
        return named
    m = _STD.match(rest)
    if m:
        token, code, suffix = m.group(1).strip(), m.group(2), m.group(3)
        kind = "gen" if pod else ("load" if _LOAD_SUFFIX.match(suffix) else "pnode")
        return NodeName(node, base, token, kind, code, suffix, tuple(digits.get(code, ())))
    m = _OTHER.match(rest)
    if m:
        return NodeName(node, base, m.group(1).strip(), "gen" if pod else "other", suffix=m.group(2))
    return NodeName(node, base, rest.strip() or None, "other")


def _node_part(node: str, base: str, rest: str) -> NodeName | None:
    """`ASPX_LNODEBR2`, `9OAKS_1_BESS1GNODE`: the first `_` part naming `LNODE` or `GNODE` makes a load or generator
    node, its station the token before that part (the standard form's token when the part follows `TOKEN_d`, its digit
    kept but read as no voltage). None when no part (but the first) names one."""
    parts = rest.split("_")
    at = next((i for i, x in enumerate(parts) if i > 0 and _NODE_PART.search(x)), None)
    if at is None:
        return None
    head, suffix = "_".join(parts[:at]), "_".join(parts[at:])
    kind = "load" if "LNODE" in _NODE_PART.findall(suffix)[0] else "gen"
    m = _HEAD.match(head)
    if m:
        return NodeName(node, base, m.group(1).strip(), kind, m.group(2), suffix)
    return NodeName(node, base, head.strip() or None, kind, suffix=suffix)


def _baa_point(node: str, base: str, baa: str, rest: str) -> NodeName:
    """`AZPS_SAGEPEAK500`, `AZPS_TWINBUTTE345_TEPC`: the point and the kV in its name. `X.Y` names an interface."""
    if "." in rest:
        return NodeName(node, base, None, "interface", baa=baa)
    rest = _TAIL.sub("", rest)
    m = _POINT.match(rest)
    point, kv = (m.group(1), m.group(2)) if m and m.group(1) else (rest, None)
    return NodeName(node, base, point.strip("_ ") or rest, "pnode", kvs=(float(kv),) if kv else (), baa=baa)


def stations(nodes: Iterable[str], kv_digit: Mapping[str, tuple[float, ...]] | None = None) -> dict[str, list[NodeName]]:
    """Station name → the parsed nodes at it (aggregates, interfaces and every `-APND` id left out)."""
    out: dict[str, list[NodeName]] = {}
    for n in nodes:
        p = parse(n, kv_digit)
        if p.station and not p.id.strip().endswith(APND):
            out.setdefault(p.station, []).append(p)
    return out


__all__ = ["APND", "BAA", "AGGREGATE_PREFIX", "KV_DIGIT", "NodeName", "base_id", "digit_map", "parse", "stations"]
