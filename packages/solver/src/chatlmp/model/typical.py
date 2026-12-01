"""Typical parameters for the elements a person adds in the studio's Build tool: a line or a transformer between two
buses, by voltage class, and a unit's energy cost by fuel.

Lines are one overhead circuit at 60 Hz, positive sequence, per km: an ACSR conductor and a phase spacing typical of US
designs at the class, bundled above 300 kV. r is the conductor's AC resistance shared by the bundle's subconductors;
x = ω·(μ0/2π)·ln(GMD/GMR) and b = 2π·ε0·ω / ln(GMD/r) from the bundle's geometric mean radius (GMR, or the outside
radius r for b) and the phases' geometric mean distance (GMD); the rating is the conductor's ampacity times its
subconductors times √3·kV. Transformers are a bank size typical of the pair of classes, with X 0.12 pu on the bank's own
base at 300 kV and above (0.10 below) and X/R 30. tests/test_typical.py holds the 345 and 115 kV lines to ACTIVSg2000's
own (the public Texas2k case).

Sources. The conductor data (outside diameter, GMR, 60 Hz AC resistance and approximate current-carrying capacity) are
the values tabulated in Glover, Sarma and Overbye, *Power System Analysis and Design*, Table A.4 (ACSR conductor
characteristics). Everything else is a chosen typical value, not data: which conductor and bundle each class uses, the
phase GMD per class, the 0.457 m (18 in) bundle spacing, and the banks' size, X and X/R.

A case can offer its own table (`case.meta["line_params"]`, the shape `table()` returns, with a `source`): its rows
replace the public ones class by class, and every row names where it came from. Energy costs are the studio fuel table
(`costs.studio_base_cost`)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .costs import GAS_COST, STUDIO_COST, STUDIO_JITTER

OMEGA = 2 * math.pi * 60.0
EPS0 = 8.854e-12
SOURCE = ("conductor data as tabulated in Glover, Sarma and Overbye, Power System Analysis and Design, Table A.4 (ACSR "
          "conductor characteristics); the conductor, bundle and phase spacing per class are chosen typical values")
XFMR_SOURCE = "chosen typical values for the pair of classes (bank size, X on its own base, X/R)"


@dataclass(frozen=True)
class Conductor:
    name: str
    diameter_mm: float
    gmr_mm: float
    r_ohm_km: float  # 60 Hz AC resistance (Table A.4)
    ampacity: float  # A: the table's approximate current-carrying capacity


DRAKE = Conductor("ACSR 795 kcmil (Drake)", 28.14, 11.43, 0.0798, 907.0)
CARDINAL = Conductor("ACSR 954 kcmil (Cardinal)", 30.38, 12.25, 0.0669, 996.0)
BITTERN = Conductor("ACSR 1272 kcmil (Bittern)", 34.16, 13.56, 0.0505, 1200.0)

# (kV class, conductor, subconductors, their spacing in m, the phases' GMD in m)
LINES = (
    (69.0, DRAKE, 1, 0.0, 3.0),
    (115.0, DRAKE, 1, 0.0, 4.0),
    (138.0, DRAKE, 1, 0.0, 4.6),
    (161.0, CARDINAL, 1, 0.0, 5.5),
    (230.0, BITTERN, 1, 0.0, 7.0),
    (345.0, CARDINAL, 2, 0.457, 8.5),
    (500.0, CARDINAL, 3, 0.457, 11.5),
    (765.0, CARDINAL, 4, 0.457, 14.5),
)

# (high class, low class, bank MVA); below 35 kV on the low side is a unit's step-up or a distribution bank
BANKS = (
    (765.0, 345.0, 1500.0), (500.0, 345.0, 1200.0), (500.0, 230.0, 1000.0), (345.0, 230.0, 800.0),
    (345.0, 138.0, 600.0), (345.0, 115.0, 600.0), (345.0, 69.0, 300.0), (230.0, 138.0, 400.0), (230.0, 115.0, 400.0),
    (230.0, 69.0, 200.0), (161.0, 69.0, 150.0), (138.0, 69.0, 100.0), (115.0, 69.0, 100.0), (345.0, 20.0, 600.0),
    (230.0, 20.0, 400.0), (138.0, 20.0, 150.0), (115.0, 20.0, 100.0), (69.0, 13.8, 50.0),
)


def _bundle(radius: float, n: int, spacing: float) -> float:
    """The geometric mean radius of n subconductors on a circle (spacing between neighbours), from one's `radius`."""
    if n == 1:
        return radius
    a = spacing / (2 * math.sin(math.pi / n))
    return (n * radius * a ** (n - 1)) ** (1 / n)


def line_row(kv: float, c: Conductor, n: int, spacing: float, gmd: float) -> dict:
    gmr = _bundle(c.gmr_mm / 1000, n, spacing)
    req = _bundle(c.diameter_mm / 2000, n, spacing)
    bundle = f"{n} × " if n > 1 else ""
    return {"kv": kv, "r": round(c.r_ohm_km / n, 5), "x": round(OMEGA * 2e-7 * math.log(gmd / gmr) * 1000, 4),
            "b": round(2 * math.pi * EPS0 * OMEGA / math.log(gmd / req) * 1e9, 3),
            "rate": round(math.sqrt(3) * kv * c.ampacity * n / 1000, 0),
            "label": f"{bundle}{c.name}, {gmd:g} m between phases", "source": SOURCE}


def bank_row(hv: float, lv: float, mva: float) -> dict:
    return {"hv": hv, "lv": lv, "mva": mva, "x": 0.12 if hv >= 300 else 0.10, "xr": 30.0,
            "label": f"{mva:,.0f} MVA bank", "source": XFMR_SOURCE}


def public_table() -> dict:
    return {"source": SOURCE, "lines": [line_row(*row) for row in LINES], "transformers": [bank_row(*row) for row in BANKS]}


def table(meta: dict | None = None) -> dict:
    """The table the Build tool proposes from: the public one, with a case's own rows (`meta["line_params"]`) in place
    of the public rows for the classes they cover. Lines: `kv`, `r`, `x` (Ω/km), `b` (µS/km), `rate` (MVA), `label`,
    `source`; transformers: `hv`, `lv`, `mva`, `x` (pu on the bank's own base), `xr`, `label`, `source`."""
    out = public_table()
    own = (meta or {}).get("line_params")
    if own:
        src = own.get("source") or "this case's table"
        lines = [{**r, "source": r.get("source") or src} for r in own.get("lines", [])]
        banks = [{**r, "source": r.get("source") or src} for r in own.get("transformers", [])]
        have = {r["kv"] for r in lines}
        pairs = {(r["hv"], r["lv"]) for r in banks}
        out = {"source": src,
               "lines": sorted(lines + [r for r in out["lines"] if r["kv"] not in have], key=lambda r: r["kv"]),
               "transformers": banks + [r for r in out["transformers"] if (r["hv"], r["lv"]) not in pairs]}
    return out


# Underground cable per class (kV, R, X in Ω/km, B in µS/km, MVA): chosen typical values for XLPE circuits (low X, high
# charging, a rating of the order of the class's overhead line), for a network built from a map, where a way only says it
# is a cable. Not part of the Build tool's table.
CABLES = ((69.0, 0.06, 0.15, 60.0, 100.0), (115.0, 0.04, 0.15, 60.0, 220.0), (138.0, 0.04, 0.15, 60.0, 250.0),
          (161.0, 0.04, 0.15, 60.0, 300.0), (230.0, 0.03, 0.15, 60.0, 450.0), (345.0, 0.02, 0.15, 60.0, 800.0),
          (500.0, 0.02, 0.15, 60.0, 1200.0), (765.0, 0.02, 0.15, 60.0, 1800.0))
CABLE_SOURCE = "chosen typical values for XLPE cable by class"


def cable_table() -> list[dict]:
    return [{"kv": kv, "r": r, "x": x, "b": b, "rate": mva, "label": "XLPE cable", "source": CABLE_SOURCE}
            for kv, r, x, b, mva in CABLES]


def fuel_costs() -> dict:
    """The studio fuel table as data: `cost[fuel]` in $/MWh, gas as floor + premium · exp(−Pmax / scale), and the
    per-unit spread an added unit without its own cost gets on top."""
    floor, premium, scale = GAS_COST
    return {"cost": dict(STUDIO_COST), "gas": {"floor": floor, "premium": premium, "scale_mw": scale},
            "jitter": STUDIO_JITTER, "source": "the studio fuel table"}


def payload(meta: dict | None = None) -> dict:
    """What the network payload carries for the Build tool (api/serialize.py)."""
    return {**table(meta), "fuel": fuel_costs()}
