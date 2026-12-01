"""Station adjacency from SPP's constraint and flowgate text.

SPP names the elements it monitors and the contingencies it studies with EMS station codes. The station codes below
are invented, in the shapes SPP's files use:

| Where | Text | Reads as |
|---|---|---|
| contingent facility | `OKGE CSWS:BRIARWDE BRISK_RD:345:2:` | a 345 kV line, OKGE's BRIARWDE to CSWS's BRISK_RD |
| contingent facility | `WAUE:KELPDALE OTTERBRK:115:1:9` | a 115 kV line, both ends WAUE's |
| contingent facility | `SPS:QUILLRD XF QUILLRD_230_345:345 230` | a transformer at SPS's QUILLRD: voltages, no edge |
| monitored facility | `LN GRVL_TMP - KIN_ES` | a line, no voltage and no area |
| flowgate element | `LN FARVIEW7 - BELMA_NO 345 kV` | a 345 kV line; the file gives each end's area |

Each published line is an adjacency between two market stations (the matcher's `StationGraph`). A transformer gives a
station's voltages only. What cannot be read is left out, never guessed. The bus numbers in the flowgate files (IDC
numbers) are not read here at all.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_CONTINGENT = re.compile(r"^(?P<owners>[A-Z0-9_-]+(?: [A-Z0-9_-]+)?):(?P<body>[^:]+):(?P<kv>[0-9.]+(?: [0-9.]+)*)(?::.*)?$")
_ELEMENT = re.compile(r"^(?P<type>LN|XFMR)\s+(?P<a>\S+)\s+-\s+(?P<b>\S+?)(?:\s+(?P<kv>[0-9.]+(?:/[0-9.]+)*)\s*kV)?\s*$", re.I)
LOW_SIDE_KV = 60.0


@dataclass(frozen=True)
class Facility:
    """One element read from a text: a line (`a` to `b`) or a transformer (`a` alone). Areas are None when the text does
    not give them; `kvs` holds what it states."""

    kind: str  # line | transformer
    a: str
    b: str | None
    area_a: str | None
    area_b: str | None
    kvs: tuple[float, ...]
    source: str


def _numbers(text: str) -> tuple[float, ...]:
    return tuple(float(x) for x in re.split(r"[ /]+", text.strip()) if x)


def contingent(text: str, source: str = "contingent") -> Facility | None:
    m = _CONTINGENT.match(text.strip())
    if not m:
        return None
    owners = m.group("owners").split()
    tokens = m.group("body").split()
    kvs = _numbers(m.group("kv"))
    if len(tokens) == 2:
        return Facility("line", tokens[0], tokens[1], owners[0], owners[-1], kvs, source)
    if len(tokens) >= 2 and tokens[1].upper() == "XF":
        return Facility("transformer", tokens[0], None, owners[0], None, kvs, source)
    return None


def element(text: str, source: str = "element", area_a: str | None = None, area_b: str | None = None,
            kv: float | None = None) -> Facility | None:
    m = _ELEMENT.match(text.strip())
    if not m:
        return None
    kvs = _numbers(m.group("kv")) if m.group("kv") else ((kv,) if kv is not None else ())
    if m.group("type").upper() == "XFMR" or m.group("a") == m.group("b"):
        return Facility("transformer", m.group("a"), None, area_a, None, kvs, source)
    return Facility("line", m.group("a"), m.group("b"), area_a, area_b, kvs, source)
