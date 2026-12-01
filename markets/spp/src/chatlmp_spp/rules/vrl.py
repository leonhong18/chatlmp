"""SPP's Violation Relaxation Limits (VRLs): the penalty classes and the detection of VRL-priced shadow prices.

Sources: Tariff Attachment AE Addendum 1 and IMP Rev 121 §4.1.4 Exhibit 4-1 (the VRL table), §4.1.4.1 (relaxation:
the limit is raised to the solved flow and the shadow price ends "approximately equal to" the VRL; worked example
100 MW limit, 107 MW flow, SP about $1,495), §4.1.4.2 (monthly VRL-use reports); the 2021 and 2025 VRL analyses (the
graduated schedule until 2023-05-31, flat $1,500 from 2023-06-01); SPP-MISO JOA Att. 2 §3.1 via AE Addendum 1 (an
M2M flowgate prices at MISO's shadow price).

What the shared engine must provide (feature F6): soft constraint rows whose violation is priced by banded penalty
classes (`PenaltyClass`, basis "pct" for the loading bands), applied in both the dispatch and the pricing run, with a
penalty flag on every dual; and rows priced at an external series (M2M flowgates, priced at MISO's shadow price across the SPP-MISO boundary, F17).

Implemented: the penalty classes, each band a dated parameter key (`PenaltyClass.band_keys`; `chatlmp_markets.resolve`
fills the numbers in force on a day, so one market definition serves a replay before 2023-06-01 too), and `classify`,
which labels a published shadow price as VRL-priced, external (M2M) or redispatch.
"""
from __future__ import annotations

from chatlmp_markets import PenaltyClass

from ..tables import Reader

M2M_SERIES = "series:m2m.miso_shadow_price"  # MISO's shadow price on a coordinated flowgate (references.py)
PENALTY_TABLE = "spp.vrl"  # the one penalty table both runs use (penalty.vrl.applies_in_runs)
RAISE_TO_FLOW = "spp.vrl.raise_to_flow"  # the relaxation transform of the pricing run (IMP §4.1.4.1)


def operating_band_keys(r: Reader) -> tuple[tuple[float, str], ...]:
    """(overload % at which the band starts, its key), from `penalty.vrl.operating.band_edges_pct`."""
    edges = [int(e) for e in r.numbers("penalty.vrl.operating.band_edges_pct")]
    out = [(float(a - edges[0]), f"penalty.vrl.operating.band_{a}_{b}") for a, b in zip(edges, edges[1:])]
    out.append((float(edges[-1] - edges[0]), f"penalty.vrl.operating.band_over_{edges[-1]}"))
    return tuple(out)


def runs_using_vrls(r: Reader) -> tuple[str, ...]:
    """The runs the VRLs apply in, and the relaxation rule they price (raise_limit_to_solved_flow)."""
    if r.text("penalty.relaxation_rule") != "raise_limit_to_solved_flow":
        raise ValueError(f"spp tables on {r.day}: penalty.relaxation_rule is {r.value('penalty.relaxation_rule')!r}")
    return r.items("penalty.vrl.applies_in_runs")


def penalty_classes(r: Reader) -> tuple[PenaltyClass, ...]:
    m2m = r.text("penalty.vrl.operating.m2m")
    if m2m != "external_shadow_price:MISO":
        raise ValueError(f"spp tables on {r.day}: penalty.vrl.operating.m2m is {m2m!r}; revise the M2M class")
    def one(key: str) -> tuple[tuple[float, str], ...]:
        """A single band from zero violation (the key must hold on the build day)."""
        r.number(key)
        return ((0.0, key),)

    bands = operating_band_keys(r)
    for _, key in bands:
        r.number(key)
    return (
        PenaltyClass("operating", (), "pct", band_keys=bands),
        PenaltyClass("operating_m2m", (), "pct", external=M2M_SERIES),
        PenaltyClass("power_balance", (), "margin_mw", band_keys=one("penalty.vrl.global_power_balance")),
        PenaltyClass("resource_capacity", (), "margin_mw", band_keys=one("penalty.vrl.resource_capacity")),
        PenaltyClass("resource_ramp", (), "margin_mw", band_keys=one("penalty.vrl.resource_ramp")),
        PenaltyClass("regup_spin", (), "margin_mw", band_keys=one("penalty.vrl.regup_spin")),
    )


def is_vrl_priced(shadow_price: float | None, r: Reader, *, m2m: bool = False) -> bool:
    """Whether a published shadow price was set by the VRL (the penalty table) rather than by redispatch or MISO."""
    return shadow_price is not None and classify(shadow_price, r, m2m=m2m) == "vrl"


def classify(shadow_price: float, r: Reader, *, m2m: bool = False, rel_tol: float = 0.01) -> str:
    """Label one published transmission shadow price: "external" on an M2M flowgate, "vrl" when its magnitude is
    within `rel_tol` of an operating-constraint VRL band (IMP §4.1.4.1: about $1,495 against $1,500), otherwise
    "redispatch". `rel_tol` is this package's screening tolerance, not a market parameter."""
    if m2m:
        return "external"
    sp = abs(shadow_price)
    for _, key in operating_band_keys(r):
        v = r.number(key)
        if abs(sp - v) <= rel_tol * v:
            return "vrl"
    return "redispatch"


__all__ = ["M2M_SERIES", "PENALTY_TABLE", "RAISE_TO_FLOW", "classify", "is_vrl_priced", "operating_band_keys", "penalty_classes", "runs_using_vrls"]
