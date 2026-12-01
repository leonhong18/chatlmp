"""Signs of IESO's price identities, read from the formula rows (feature F1).

Source: MR Ch.7 App. 7.5 s.23.3.1.2 (`losses.lmp_formula`: LMP = PRef + PLoss + PCong) and s.23.3.2
(`interchange.icp_formula`: ExtLMP = IntLMP + ICP; ICP = PExtCong + PNISL). Every term is added, so every
component's sign is +1 in every IESO source; parsing the rows (instead of writing +1) makes a future sign change in
the tables fail loudly here rather than silently in E0.

The shared engine provides the identity check itself (`chatlmp_markets.model.components.PriceSchema`).
"""
from __future__ import annotations

import re

# IESO's formula terms -> the component ids of the Market (chatlmp_markets STANDARD ids plus IESO's two intertie
# components). PIntCong is the internal congestion at an intertie's border bus, the same component as PCong.
TERMS = {"PRef": "energy", "PLoss": "loss", "PCong": "congestion", "PIntCong": "congestion",
         "PExtCong": "ext_congestion", "PNISL": "nisl"}

_TERM = re.compile(r"([+-]?)\s*([A-Za-z][A-Za-z0-9]*)")


def equations(formula: str) -> dict[str, str]:
    """{left side: right side} of a formula row such as 'LMP=PRef+PLoss+PCong; PLoss=MglLoss*PRef'."""
    out = {}
    for part in formula.split(";"):
        if "=" in part:
            lhs, rhs = part.split("=", 1)
            out[lhs.strip()] = rhs.strip()
    return out


def signs(expression: str) -> dict[str, int]:
    """{term: +1 or -1} of a sum such as 'PRef+PLoss+PCong'. Refuses products and anything that is not a plain sum."""
    s = expression.replace(" ", "")
    if any(op in s for op in "*/()"):
        raise ValueError(f"not a plain sum of terms: {expression!r}")
    out: dict[str, int] = {}
    pos = 0
    for m in _TERM.finditer(s):
        if m.start() != pos or (pos > 0 and not m.group(1)):
            raise ValueError(f"not a plain sum of terms: {expression!r}")
        out[m.group(2)] = -1 if m.group(1) == "-" else 1
        pos = m.end()
    if pos != len(s) or not out:
        raise ValueError(f"not a plain sum of terms: {expression!r}")
    return out


def lmp_signs(lmp_formula: str) -> dict[str, int]:
    """{component id: sign} of a nodal LMP from `losses.lmp_formula`."""
    eq = equations(lmp_formula)
    return {TERMS[t]: s for t, s in signs(eq["LMP"]).items()}


def intertie_signs(lmp_formula: str, icp_formula: str) -> dict[str, int]:
    """{component id: sign} of an intertie LMP: the internal border price (the nodal identity) plus the ICP terms of
    `interchange.icp_formula` (ExtLMP = IntLMP + ICP; ICP = PExtCong + PNISL)."""
    eq = equations(icp_formula)
    outer = signs(eq["ExtLMP"])
    if set(outer) != {"IntLMP", "ICP"}:
        raise ValueError(f"unexpected intertie identity {eq['ExtLMP']!r}")
    out = {c: outer["IntLMP"] * s for c, s in lmp_signs(lmp_formula).items()}
    for t, s in signs(eq["ICP"]).items():
        out[TERMS[t]] = outer["ICP"] * s
    return out
