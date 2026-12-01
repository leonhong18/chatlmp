"""NYISO's Transmission Shortage Cost: graduated penalty curves on the constraint reliability margin.

Source: MST 17.1.4 (2026-09-16 version FID5470): a six-step
curve on the constraint reliability margin (CRM, normally 20 MW) at $200/$350/$600/$1,500/$2,500 and $4,000 beyond the
CRM, each step's MW rounded to the nearest whole MW; a two-step curve for Identified Facilities (generation pockets,
CRM normally 5 MW) at $100 and $250; zero-margin facilities capped at $4,000 with the limit raised to the achievable
flow plus 0.2 MW; the curve applied **collectively** to all contingency constraints of one facility or interface, and
only the most limiting of redundant in-series or parallel constraints binding. The six-step curve replaced the legacy
two-step one ($350 for 5 MW, $1,175 for 15 MW) on 2023-11-14 (`timeline.tsc_six_step.effective`). Tables:
`params/penalties.csv`.

**Classes in the `Market`.** One `PenaltyClass` per regime and facility kind: `tsc` (six-step at the default CRM),
`tsc_identified`, `tsc_zero_margin`, and before the six-step curve `tsc_legacy`. All are `collective`. The classes
hold dated parameter keys (`band_keys`: margin MW from, price key), so one definition serves every day and
`chatlmp_markets.model.dated.resolve` fills the prices in force. `Market` definitions are by day (`market.on`):
a class with no price row on a day is left out of that day's market, so the shortage-curve regime follows the date
(the legacy curve before 2023-11-14, the six-step curve after). Every run names the penalty table `nyiso.tsc`; a
facility-specific CRM goes through `class_for`.

Implemented: the classes, `bands_for_crm` for any CRM (cumulative boundaries rounded, step 6 from the CRM), `class_for`
(a class for a non-default CRM has its own id, `crm_class_id`), `relaxed_limit`. Open: which facilities have a
non-default CRM or are Identified Facilities (`penalties.tsc.nonstandard_crm_list`, not located); temporary changes
of up to 90 days that are not in the tariff text (`penalties.tsc.temporary_modification_max_days`).

Engine needs: banded slack applied once per facility across its contingency rows (`collective`), the
redundant-constraint rule, and limit relaxation for zero-margin rows; a penalty-priced flag on every dual.
"""
from __future__ import annotations

import math
from datetime import date
from fractions import Fraction

from chatlmp_markets import PenaltyClass
from chatlmp_markets.params import MissingParam

from . import Builder, EngineNeeded

TABLE_ID = "nyiso.tsc"
SIX = "penalties.tsc.step"
STEPS = 6


def _keys_for_crm(table, day: date, crm_mw: float) -> tuple[tuple[float, str], ...]:
    """The six-step curve as (margin MW from, price key) pairs for constraint reliability margin `crm_mw` on `day`.
    MST 17.1.4 defines step k as capacity "equal to or less than" a cumulative share of the CRM and step 6 as capacity
    "greater than the applicable constraint reliability margin", each step's MW value rounded to the nearest whole
    number: so the cumulative boundaries are rounded (exact decimal arithmetic, halves up), step 5 ends at the rounded
    CRM (the CRM itself for a whole-MW margin), and a step whose rounded boundaries coincide (0 MW) is dropped."""
    crm = Fraction(str(float(crm_mw)))
    fracs = [Fraction(str(float(table.value(f"{SIX}{k}.cum_fraction_of_crm", day)))) for k in range(1, STEPS)]
    ends = [Fraction(_round(crm * f)) for f in fracs]  # step k's cumulative MW value, rounded
    if fracs[-1] != 1:
        raise ValueError(f"{SIX}{STEPS - 1}.cum_fraction_of_crm is {float(fracs[-1])}: step 5 must end at the CRM")
    keys = [f"{SIX}{k}.price_usd_mwh" for k in range(1, STEPS + 1)]
    out, start = [], Fraction(0)
    for end, k in zip(ends, keys):
        if end > start:
            out.append((float(start), k))
            start = end
    out.append((float(start), keys[-1]))  # step 6: beyond the CRM
    return tuple(out)


def _round(x: Fraction) -> int:
    return math.floor(x + Fraction(1, 2))  # "rounded to the nearest whole number" (halves up, no banker's rounding)


def bands_for_crm(table, day: date, crm_mw: float) -> tuple[tuple[float, float], ...]:
    """The six-step curve for a facility with constraint reliability margin `crm_mw`, on `day`: step k covers capacity
    up to `step{k}.cum_fraction_of_crm` × CRM, each step's MW rounded; steps that round to 0 MW are dropped."""
    return tuple((start, float(table.value(k, day))) for start, k in _keys_for_crm(table, day, crm_mw))


def six_step(table, day: date) -> PenaltyClass:
    crm = float(table.value("penalties.tsc.crm_default_mw", day))
    return PenaltyClass("tsc", bands_for_crm(table, day, crm), "margin_mw",
                        collective=bool(table.value("penalties.tsc.applied_collectively", day)))


def crm_class_id(base: str, crm_mw: float, default_mw: float) -> str:
    """The class id for margin `crm_mw`: `base` at the default margin, else `<base>_crm<MW>` (e.g. `tsc_crm10`,
    `tsc_crm12.5`), so one problem can hold a facility on the default curve and one on its own margin's curve."""
    return base if float(crm_mw) == float(default_mw) else f"{base}_crm{float(crm_mw):g}"


def identified(table, day: date, crm_mw: float | None = None) -> PenaltyClass:
    default = float(table.value("penalties.tsc.crm_identified_facility_mw", day))
    crm = float(crm_mw if crm_mw is not None else default)
    return PenaltyClass(crm_class_id("tsc_identified", crm, default),
                        ((0.0, float(table.value("penalties.tsc_identified.step1.price_usd_mwh", day))),
                                           (crm, float(table.value("penalties.tsc_identified.step2.price_usd_mwh", day)))),
                        "margin_mw", collective=bool(table.value("penalties.tsc.applied_collectively", day)))


def zero_margin(table, day: date) -> PenaltyClass:
    """No demand-curve capacity: the shadow price is capped (one band from 0) and the limit relaxes (`relaxed_limit`)."""
    return PenaltyClass("tsc_zero_margin", ((0.0, float(table.value("penalties.tsc.zero_margin_cap_usd_mwh", day))),),
                        "margin_mw", collective=True)


def legacy(table, day: date) -> PenaltyClass:
    """The pre-2023-11-14 curve: step 1 MW at its price, step 2 MW at its price (both in the tariff from 2017-06-20,
    FID1271), then the overall ceiling `penalties.tsc.max_shadow_price_usd_mwh`."""
    bands = [(0.0, float(table.value("penalties.tsc_legacy.step1.price_usd_mwh", day)))]
    start = float(table.value("penalties.tsc_legacy.step1.mw", day))
    try:
        bands.append((start, float(table.value("penalties.tsc_legacy.step2.price_usd_mwh", day))))
        start += float(table.value("penalties.tsc_legacy.step2.mw", day))
    except MissingParam:
        pass
    bands.append((start, float(table.value("penalties.tsc.max_shadow_price_usd_mwh", day))))
    return PenaltyClass("tsc_legacy", tuple(bands), "margin_mw", collective=True)


def _class(pid: str, keys: tuple[tuple[float, str], ...], collective: bool) -> PenaltyClass:
    return PenaltyClass(pid, (), "margin_mw", collective=collective, band_keys=keys)


def _has_rows(table, keys, day: date) -> bool:
    """Whether every price key of a class has a row on `day` (`resolve` needs one for each)."""
    try:
        return all(table.at(k, day) is not None for _, k in keys)
    except MissingParam:
        return False


def penalty_classes(r, day: date | None = None) -> tuple[PenaltyClass, ...]:
    """The classes in force on operating day `day` (default: the reading day), each holding its price keys and left
    out when a key has no row that day: the legacy class before `timeline.tsc_six_step.effective`, the six-step and
    Identified Facility classes from it. The band starts are read on the day too."""
    t, day = r.table, day or r.as_of
    r.v("timeline.tsc_six_step.effective")
    for k in ("penalties.tsc.applied_collectively", "penalties.tsc.step_mw_rounding",
              "penalties.tsc.zero_margin_cap_usd_mwh", "penalties.tsc.max_shadow_price_usd_mwh"):
        r.note(k)
    for k in range(1, STEPS):
        r.note(f"{SIX}{k}.cum_fraction_of_crm")
    for k in range(1, STEPS + 1):
        r.note(f"{SIX}{k}.price_usd_mwh")
    for k in ("penalties.tsc.crm_default_mw", "penalties.tsc.crm_identified_facility_mw",
              "penalties.tsc_identified.step1.price_usd_mwh", "penalties.tsc_identified.step2.price_usd_mwh",
              "penalties.tsc_legacy.step1.mw", "penalties.tsc_legacy.step1.price_usd_mwh",
              "penalties.tsc_legacy.step2.mw", "penalties.tsc_legacy.step2.price_usd_mwh"):
        r.note(k)
    six_from = t.history(f"{SIX}1.price_usd_mwh")[0].effective_from
    out = []
    if day >= six_from:
        crm = float(t.value("penalties.tsc.crm_default_mw", day))
        collective = bool(t.value("penalties.tsc.applied_collectively", day))
        id_crm = float(t.value("penalties.tsc.crm_identified_facility_mw", day))
        out.append(_class("tsc", _keys_for_crm(t, day, crm), collective))
        out.append(_class("tsc_identified", ((0.0, "penalties.tsc_identified.step1.price_usd_mwh"),
                                             (id_crm, "penalties.tsc_identified.step2.price_usd_mwh")), collective))
    elif _has_rows(t, [(0, "penalties.tsc_legacy.step1.price_usd_mwh"), (0, "penalties.tsc_legacy.step1.mw")], day):
        # before the legacy rows start (2017-06-20, FID1271) the tables hold no shortage curve: no class that day
        keys = [(0.0, "penalties.tsc_legacy.step1.price_usd_mwh")]
        start = float(t.value("penalties.tsc_legacy.step1.mw", day))
        if _has_rows(t, [(0, "penalties.tsc_legacy.step2.price_usd_mwh")], day):
            keys.append((start, "penalties.tsc_legacy.step2.price_usd_mwh"))
            start += float(t.value("penalties.tsc_legacy.step2.mw", day))
        keys.append((start, "penalties.tsc.max_shadow_price_usd_mwh"))
        out.append(_class("tsc_legacy", tuple(keys), True))
    out.append(_class("tsc_zero_margin", ((0.0, "penalties.tsc.zero_margin_cap_usd_mwh"),), True))
    return tuple(c for c in out if _has_rows(t, c.band_keys, day))


def class_for(table, day: date, facility: str = "standard", crm_mw: float | None = None) -> PenaltyClass:
    """The penalty class of a facility on `day`: `facility` is "standard", "identified" (generation pocket) or "zero"
    (zero margin); `crm_mw` overrides the default CRM where NYISO's list gives another (the list is not located)."""
    if facility == "zero":
        return zero_margin(table, day)
    six_from = table.history(f"{SIX}1.price_usd_mwh")[0].effective_from
    if day < six_from:
        return legacy(table, day)  # Identified Facilities had no separate curve before the six-step change
    if facility == "identified":
        return identified(table, day, crm_mw)
    if crm_mw is None:
        return six_step(table, day)
    default = float(table.value("penalties.tsc.crm_default_mw", day))
    return PenaltyClass(crm_class_id("tsc", crm_mw, default), bands_for_crm(table, day, crm_mw), "margin_mw",
                        collective=bool(table.value("penalties.tsc.applied_collectively", day)))


def relaxed_limit(achievable_mw: float, table, day: date) -> float:
    """A zero-margin constraint the available capacity cannot solve: its limit becomes the achievable flow plus
    `penalties.tsc.limit_relax_margin_mw`."""
    return achievable_mw + float(table.value("penalties.tsc.limit_relax_margin_mw", day))


def collective_slack(*_args, **_kwargs):
    """One banded slack per facility shared by all its contingency rows, and the redundant-constraint rule."""
    raise EngineNeeded("tsc_graduated.collective_slack", "collective banded penalties per facility")


BUILDERS = (
    Builder(TABLE_ID, class_for, (
        *(f"{SIX}{k}.cum_fraction_of_crm" for k in range(1, STEPS)),
        *(f"{SIX}{k}.price_usd_mwh" for k in range(1, STEPS + 1)), "penalties.tsc.crm_default_mw",
        "penalties.tsc.applied_collectively", "penalties.tsc.crm_identified_facility_mw",
        "penalties.tsc_identified.step1.price_usd_mwh", "penalties.tsc_identified.step2.price_usd_mwh",
        "penalties.tsc.zero_margin_cap_usd_mwh", "penalties.tsc.max_shadow_price_usd_mwh",
        "penalties.tsc_legacy.step1.mw", "penalties.tsc_legacy.step1.price_usd_mwh",
        "penalties.tsc_legacy.step2.mw", "penalties.tsc_legacy.step2.price_usd_mwh",
        "penalties.tsc.limit_relax_margin_mw", "timeline.tsc_six_step.effective"),
        doc="the transmission shortage cost class of a facility by day, kind and CRM"),
)
