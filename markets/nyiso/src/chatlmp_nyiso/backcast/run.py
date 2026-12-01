"""The NYISO ladder end to end, per rung, from recorded NYISO-format files to a scoreboard.

`run(rung)` scores E0, E1 or E2 over the recorded days and returns a report dict: `ok`, the reasons, the score rows,
the hard bars' results, the report-only items, the days skipped and why, and what the adapters noticed in the files
(`issues`). `markets.backcast --market nyiso` scores the same rungs one price source at a time (`--source`); `run` adds
what that op cannot reach (all four sources in one report, zones with fitted weights, the seconds-weighted check, the
read-off bar). E2 here is the same `Harness` the op runs.

    python -m chatlmp_nyiso.backcast.run E0 [--root DIR] [--day 2026-07-14 ...]

**The verdict** (`ok`) is three-valued, as the shared scoreboard's: True when every hard bar passes and no check of
the rung gave a reason, False when one fails, None when nothing was checked (a rung with no hard bar: E2). Not checked
is not passed: the report's notes lead with "not checked", and the command exits 0 only on True. A recorded file that
cannot be read is a skipped day with the reason and a reason of the rung, never a traceback.

**Invented data.** The report leads with `synthetic`, the warning `markets.backcast` leads with when the archive is a
test world (its `SYNTHETIC` file), null for real data; `provenance.synthetic` says the same as true or false.

**E0.** Each source of `Rung.config["sources"]` on every recorded day: the shared `check_e0` (identity, one energy price
per interval, nothing priced away from the energy price where nothing binds, and the day's coverage: a cut file fails),
whose reasons are the rung's, and the identity as hard bars, counted over the source's own rows. A zonal source's zones
are recomputed from the generator file read beside it with the fitted weights (`backcast.zones`, marked inferred,
report-only): that recompute is scored in its own check (`zones` in the report), outside the verdict. The hourly
time-weighted real-time files are recomputed from the RTD intervals, weighted by seconds (`time_weighted:<zone>`, and
`time_weighted:generators` over every generator bus, report-only). Without the day's constraint file the hour classes
are read from the posted congestion component (a note says so), never all uncongested.

**E1.** Each generator source (day-ahead, real time) per day: read-off, held-out congestion and losses (report-only:
`E1Spec.report_only`), the rest of the shared E1 checks as reasons. The day-ahead read-off spread is the verified bar
(`ladder.READOFF_BAR`), over the pairs read at least twice where rounding alone cannot explain a spread of that size,
at buses inside New York (`_internal`); it is built whether or not anything was read off, so an archive with nothing
to read fails on its `min_n`. Real time's is scored as `readoff_spread_rt`, report-only, over every pair read at least
twice, with its rounding bound beside it. A read-off row is classed by its day, so a day in a flagged window never
enters the bar. DNI rows are left out of E1 (the provider marks them `sign_bearing` false): they are inter-hour
interchange limits, their posted cost has no fixed sign and they move one proxy bus only.

**E2.** The masked-supply copper plate through the harness; every target is report-only (inferred), so E2 is not
checked when it scored hours, and fails when it scored none.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Iterable
from typing import Any

import pandas as pd
from chatlmp_markets import timeline as tl
from chatlmp_markets.backcast import (Bar, E0Spec, HourClassifier, ResultStore, Harness, check_e0, check_e1,  # noqa: F401
                                      decompose, e0_spec, e1_spec, from_rows, score)
from chatlmp_markets.data import unread
from chatlmp_markets.model import ModelError
from chatlmp_markets.model.dated import resolve

from .. import market as market_module
from .. import tables
from ..data._base import AdapterError
from ..rules import components as comps
from . import ladder as L
from . import provider as prov
from . import zones as Z

UNREADABLE = (AdapterError, ModelError)  # a recorded file that cannot be read, or read as one price per interval


def rung_config(rung: str) -> dict:
    return next(dict(r.config) for r in market_module.MARKET.ladder if r.id == rung)


def _classifier(rung: str) -> HourClassifier:
    return HourClassifier.from_config(rung_config(rung)["classifier"])


def _day_market(day: dt.date):
    return resolve(market_module.on(day), tables.table(), day)


def _read(value, issues: list[str] | None, where: str):
    """The frame of a provider's `Read`, its findings added to `issues` under `where`."""
    frame, found = unread(value)
    if issues is not None:
        issues.extend(f"{where}: {x}" for x in found)
    return frame


def _frame(data: prov.NyisoData, day: dt.date, source: str, issues: list[str] | None = None) -> pd.DataFrame | None:
    """The source's rows; a zonal source together with the generator file of its process, so zones can be
    recomputed from their generator buses (a zone row's area and every gen row's area is NYCA)."""
    f = _read(data.prices(day, source), issues, f"{day} {source}")
    if f is None:
        return None
    if source.endswith("zone"):
        gen = _read(data.prices(day, source.replace("zone", "gen")), None, "")  # its findings are the zonal read's already
        if gen is None:
            return None
        f = pd.concat([f, gen], ignore_index=True)
    return f


def _labelled(rows: pd.DataFrame, source: str) -> pd.DataFrame:
    if not len(rows):
        return rows
    return rows.assign(metric=rows.metric.map(lambda m: f"{m}:{source}"))


def _binding(cons: pd.DataFrame | None, spec: E0Spec) -> dict | None:
    """Binding constraints per interval, or None when the constraint file is missing or the source's list is not
    complete (`ladder.CONSTRAINTS_COMPLETE`): the hour classes are then read from the posted congestion component
    (`E0Report.rows_for_scoreboard`), and no interval is read as unconstrained."""
    if cons is None or not spec.constraints_complete:
        return None
    return cons.groupby("interval_end").size().to_dict() if len(cons) else {}


def _unconstrained(frame: pd.DataFrame, spec: E0Spec, binding: dict | None) -> list | None:
    return None if binding is None else [t for t in pd.unique(frame[spec.interval]) if t not in binding]


def _unreadable(rung: str, source: str, day: dt.date, e: Exception, skipped: list, reasons: list) -> None:
    skipped.append({"rung": rung, "source": source, "day": day.isoformat(), "reason": f"cannot read its files: {e}"})
    reasons.append(f"{rung} {source} {day}: cannot read its files: {e}")


# ---- zones -----------------------------------------------------------------------------------------------------------
def _internal_zones(market) -> list[str]:
    return [l.id for l in market.locations if l.kind == "zone" and l.weights and l.weights.startswith("zone.")]


def fit_zone_weights(data: prov.NyisoData, days: Iterable[dt.date], source: str) -> dict[str, Z.ZoneFit]:
    """The zone weights for `source` fitted over `days` (canonical signs from `decompose`). {} when the generator list or
    the frames are missing. Every fit is `Z.PROVENANCE` (inferred)."""
    snapshot = data.files.snapshot("generators")
    if snapshot is None:
        return {}
    zone_of = {r.name: r.zone for r in snapshot.records}
    spec = e0_spec(market_module.MARKET, source)
    frames = []
    days = list(days)
    for day in days:
        try:
            f = _frame(data, day, source)
        except UNREADABLE:
            continue  # the day's own E0 says why
        if f is not None:
            frames.append(f)
    if not frames:
        return {}
    market = market_module.on(max(days))
    return Z.fit_zones(decompose(market, spec, pd.concat(frames, ignore_index=True)), _internal_zones(market), zone_of)


# ---- E0 --------------------------------------------------------------------------------------------------------------
def run_e0(data: prov.NyisoData, days: list[dt.date]) -> dict:
    cfg = rung_config("E0")
    clf = _classifier("E0")
    frames, skipped, reports, zones, notes, issues, reasons = [], [], {}, {}, [], [], []
    for s in cfg["sources"]:
        source = s["source"]
        spec = e0_spec(market_module.MARKET, source)
        process = comps.SOURCES[source][1]
        aggs = []
        if source.endswith("zone"):
            fits = fit_zone_weights(data, days, source)
            aggs = [f.aggregate() for f in fits.values()]
            if fits:
                notes.append(f"{source}: zone weights fitted for {len(fits)} zones (provenance inferred, report-only): "
                             + "; ".join(f"{z}: held-out MAE {f.heldout_mae:.4f}" for z, f in sorted(fits.items())))
            else:
                notes.append(f"{source}: zones not recomputed: no generator list or no generator rows inside a zone")
        for day in days:
            try:
                frame = _read(data.prices(day, source), issues, f"{day} {source}")
                # an incomplete list (real time) is not read: it could say nothing about any interval
                cons = _read(data.constraints(day, price_source=source), issues, f"{day} {source}") \
                    if spec.constraints_complete else None
                both = _frame(data, day, source) if aggs and frame is not None else None
            except UNREADABLE as e:
                _unreadable("E0", source, day, e, skipped, reasons)
                continue
            if frame is None:
                skipped.append({"rung": "E0", "source": source, "day": day.isoformat(),
                                "reason": f"no recorded {prov.PRODUCT[source]} file for the day"})
                continue
            m = _day_market(day)
            binding = _binding(cons, spec)
            if cons is None and spec.constraints_complete:
                notes.append(f"E0 {source} {day}: no {prov.CONSTRAINTS[process]} file: hour classes read from the posted "
                             "congestion component, not from the constraint file")
            rep = check_e0(m, spec, frame, unconstrained=_unconstrained(frame, spec, binding), day=day)
            frames.append(_labelled(rep.rows_for_scoreboard(clf, binding), source))
            reports[(source, day.isoformat())] = rep
            if rep.reasons:
                reasons.append(f"E0 {source} {day}: " + " | ".join(rep.reasons))
            if both is not None:  # the zones from their generator buses: report-only, outside the verdict
                z = check_e0(m, spec, both, aggregates=aggs)
                rows = z.rows_for_scoreboard(clf, binding)
                frames.append(_labelled(rows[rows.metric.str.startswith("aggregate:")], source))
                zones[(source, day.isoformat())] = z
    frames += _time_weighted(data, days, clf)
    notes += [f"E0 {s['source']}: the constraint list is not complete in real time, so no interval is read as "
              "unconstrained and the hour classes come from the posted congestion (ladder.CONSTRAINTS_COMPLETE)"
              for s in cfg["sources"] if not e0_spec(market_module.MARKET, s["source"]).constraints_complete]
    bars = [Bar("E0", f"identity:{s['source']}", b["stat"], float(b["le"]), int(b["min_n"]))
            for s in cfg["sources"] for b in [(s.get("bars") or cfg["bars"])["identity"]]]
    return {**_finish("E0", frames, bars, skipped, notes, reports, reasons), "zones": zones,
            "issues": list(dict.fromkeys(issues))[:50]}


def _time_weighted(data: prov.NyisoData, days, clf) -> list[pd.DataFrame]:
    """Recompute each location's hourly time-weighted price from its RTD intervals (weights = seconds, so RTD-CAM's short
    intervals weigh less) and compare with the posted hourly file (P-4A zones, each its own metric; P-4B generator buses,
    together as `time_weighted:generators`). Report-only."""
    out = []
    pairs = (("rt-lbmp-zone", "rt-tw-lbmp-zone", lambda loc: f"time_weighted:{loc}"),
             ("rt-lbmp-gen", "rt-tw-lbmp-gen", lambda loc: "time_weighted:generators"))
    for day in days:
        for rt_product, tw_product, metric in pairs:
            try:
                rt = data.files.table(rt_product, day)
                tw = data.files.table(tw_product, day)
            except UNREADABLE:
                continue  # report-only; the day's E0 of the same file says why
            if rt is None or tw is None:
                continue
            rows = []
            posted = {(r.name, r.interval_end): r.lbmp for r in tw.records}
            by_loc: dict[str, list] = {}
            for r in rt.records:
                if not r.advisory:
                    by_loc.setdefault(r.name, []).append((tl.Interval(r.interval_end, r.seconds), r.lbmp))
            for loc, pts in by_loc.items():
                for h in tl.time_weighted(pts, 3600):
                    if (loc, h.end) in posted:
                        rows.append({"interval_end": h.end, "metric": metric(loc), "error": h.value - posted[loc, h.end]})
            if rows:
                f = pd.DataFrame(rows)
                f["hour_class"] = [clf.classify(t) for t in f.interval_end]
                f["rung"] = "E0"
                out.append(f[["rung", "metric", "hour_class", "error", "interval_end"]])
    return out


def _internal(ro: pd.DataFrame, market) -> pd.DataFrame:
    """The read-off rows of buses inside New York (`ladder.READOFF_BAR`'s comment says why a proxy bus is not read)."""
    proxies = {l.id for l in market.locations if l.kind == "proxy"}
    return ro[~ro.location.isin(proxies)]


def _readoff_pairs(ro: pd.DataFrame, process: str) -> pd.DataFrame:
    """The read-off pairs a process scores: every (constraint, location) pair read at least twice; day ahead (the bar)
    only those whose rounding bound cannot exceed the bar, real time all of them, the bound kept beside each."""
    keep = ro.n >= L.READOFF_BAR["min_reads"]
    if process == L.READOFF_BAR["process"]:
        keep &= ro.bound <= L.READOFF_BAR["max_spread"]
    return ro[keep]


# ---- E1 --------------------------------------------------------------------------------------------------------------
def run_e1(data: prov.NyisoData, days: list[dt.date]) -> dict:
    clf = _classifier("E1")
    frames, skipped, reports, notes, issues, reasons = [], [], {}, [], [], []
    spreads: dict[str, list[pd.DataFrame]] = {"da": [], "rt": []}
    e0cfg = rung_config("E0")
    for s in e0cfg["sources"]:
        source = s["source"]
        if source.endswith("zone"):
            continue
        process = "rt" if source.startswith("realtime") else "da"
        spec = e0_spec(market_module.MARKET, source)
        for day in days:
            try:
                frame = _read(data.prices(day, source), issues, f"{day} {source}")
                cons = _read(data.constraints(day, price_source=source), issues, f"{day} {source}")
            except UNREADABLE as e:
                _unreadable("E1", source, day, e, skipped, reasons)
                continue
            if frame is None or cons is None:
                what = prov.PRODUCT[source] if frame is None else prov.CONSTRAINTS[process]
                skipped.append({"rung": "E1", "source": source, "day": day.isoformat(),
                                "reason": f"no recorded {what} file for the day"})
                continue
            m = _day_market(day)
            binding = _binding(cons, spec)
            e0 = check_e0(m, spec, frame, unconstrained=_unconstrained(frame, spec, binding))
            dni = int((~cons.sign_bearing.astype(bool)).sum())
            if dni:
                notes.append(f"E1 {source} {day}: {dni} DNI row(s) left out: inter-hour interchange limits, not transmission "
                             "constraints; the congestion they cause at their proxy bus stays in the residual")
            e1 = check_e1(m, e1_spec(m, source), e0, cons)
            frames.append(_labelled(e1.rows_for_scoreboard(clf, binding), source))
            reports[(source, day.isoformat())] = e1
            ro = e1.readoff
            if len(ro):
                ro = _readoff_pairs(_internal(ro, m), process)
                cls = "flagged" if clf.is_flagged(day) else "normal"  # a read-off pair spans its day: classed by it
                spreads[process].append(ro.assign(source=source, day=day.isoformat(), hour_class=cls))
            if e1.reasons:
                reasons.append(f"E1 {source} {day}: " + " | ".join(e1.reasons))
            notes += [f"E1 {source} {day}: {n}" for n in e1.notes if "report-only" in n]
    for process, metric in (("da", "readoff_spread"), ("rt", "readoff_spread_rt")):
        if spreads[process]:
            ro = pd.concat(spreads[process], ignore_index=True)
            frames.append(pd.DataFrame({"rung": "E1", "metric": metric, "hour_class": ro.hour_class.to_numpy(),
                                        "error": ro.spread.to_numpy(float), "interval_end": pd.NaT}))
            if process == "rt" and len(ro):
                notes.append(f"E1 real time (report-only): {len(ro)} read-off pairs read at least twice, spread up to "
                             f"{ro.spread.max():.4f} where rounding alone explains up to {ro.bound.max():.4f}")
    bars = [Bar("E1", "readoff_spread", "max", L.READOFF_BAR["max_spread"], L.READOFF_BAR["min_n"])]
    if not spreads["da"]:
        notes.append("E1: no (constraint, location) pair was read at least twice day ahead in single-binding intervals "
                     "with shadow prices large enough to read to the read-off bar")
    return {**_finish("E1", frames, bars, skipped, notes, reports, reasons), "issues": list(dict.fromkeys(issues))[:50]}


# ---- E2 --------------------------------------------------------------------------------------------------------------
def run_e2(data: prov.NyisoData, days: list[dt.date], variant: str | None = None, explicit: bool = False) -> dict:
    """E2 over `days`. A day asked for by name (`explicit`) that has no inputs is a reason; the default (every recorded
    price day) skips the days whose bids are not released yet, as most recent days are."""
    model = data.hour_model()
    variant = variant or model.default_variant
    harness = Harness(model, ResultStore(data.results_root(), **dict(data.store_layout())))
    notes, reasons, skipped = [], [], []
    have = set(model.days())
    wanted = []
    for d in days:
        why = model.source.unreadable(d)
        if why:  # a recorded file that cannot be read: the day is not scored, and the rung says so
            _unreadable("E2", "E2 inputs", d, why, skipped, reasons)
        elif d not in have:
            skipped.append({"rung": "E2", "day": d.isoformat(),
                            "reason": "no recorded bids, prices, bid load or interface flows for the day"})
            if explicit:
                reasons.append(f"E2 {d}: not scored: no recorded bids, prices, bid load or interface flows")
        elif not _has_target(model.source, d):  # the commitment has nothing to be fitted to: no hour can clear
            lack = model.source.missing(d, list(model.hours(d))[0])
            why = f"no hour has both its bid load and its net interchange ({'; '.join(lack)})"
            skipped.append({"rung": "E2", "day": d.isoformat(), "reason": why})
            reasons.append(f"E2 {d}: not scored: {why}")
        else:
            wanted.append(d)
    if wanted:
        harness.run({d: list(model.hours(d)) for d in wanted}, variant)
    rows = harness.load(variant, wanted) if wanted else pd.DataFrame()
    frames = [from_rows(rows, "E2", model.scored_metrics())] if len(rows) else []
    if not any(len(f) for f in frames):
        notes.append("nothing scored: no day in the window had what this rung needs")
        reasons.append("nothing scored in the window")
    if len(rows) and "solve_status" in rows:
        lack = rows[rows.solve_status == "missing_input"]
        if len(lack):  # as markets.backcast: a hour not cleared for a missing input is a reason, never "not checked"
            said = "; ".join(f"{r.day} HE{r.hour}: {r.missing}" for r in lack.head(10).itertuples())
            notes.append(f"E2: {len(lack)} hour(s) not cleared for a missing input, left out of the scores: {said}")
            reasons.append(f"E2: {len(lack)} hour(s) not cleared for a missing input (first: {said[:300]})")
    out = _finish("E2", frames, [], skipped, notes, {}, reasons)
    out["variant"] = variant
    out["rows"] = rows
    out["issues"] = list(dict.fromkeys(x for d in wanted for x in model.source.findings(d)))[:50]
    return out


def _has_target(source, day: dt.date) -> bool:
    """Some hour of `day` publishes demand and net interchange: what the commitment inference fits to."""
    agg = source.aggregates(day)
    return bool(agg["generation"].notna().any()) if len(agg) else False


# ---- shared ----------------------------------------------------------------------------------------------------------
NOT_CHECKED = {"E2": "not checked: E2 has no hard bar (every target is inferred and report-only), so its scores are "
                     "reported, never a pass"}


def _finish(rung: str, frames, bars, skipped, notes, reports, reasons=()) -> dict:
    cfg = rung_config(rung) if rung != "E1" else {}
    usable = [f for f in frames if f is not None and len(f)]
    frame = pd.concat(usable, ignore_index=True) if usable else pd.DataFrame(columns=["rung", "metric", "hour_class", "error"])
    sb = score(frame, "nyiso", bars, notes)
    reasons = [*sb.reasons, *reasons]
    ok = False if reasons or sb.ok is False else sb.ok
    if ok is None:
        sb.notes.insert(0, NOT_CHECKED.get(rung, f"not checked: {rung} has no hard bar here"))
    report_only = {}
    if rung == "E2":
        for metric, target in cfg.get("report_only", {}).items():
            st = sb.stat("E2", metric, "uncongested", target["stat"])
            report_only[metric] = {"status": target["status"], "target": target["le"], "value": st, "hour_class": "uncongested"}
    return {"market": "nyiso", "rung": rung, "ok": ok, "reasons": reasons, "scoreboard": sb, "skipped": skipped,
            "report_only": report_only, "reports": reports,
            "status": L.TERMS[rung]}


def _days(data: prov.NyisoData, days: Iterable[dt.date] | None) -> list[dt.date]:
    return sorted(days) if days else data.price_days()


def run(rung: str, *, root=None, days: Iterable[dt.date] | None = None, variant: str | None = None) -> dict:
    """Score one rung end to end. `root` overrides the recorded-file root; `days` defaults to every recorded day. The
    report carries the archive's invented-data mark (`synthetic`, `provenance`), as `markets.backcast` does."""
    data = prov.NyisoData(root)
    d = _days(data, days)
    if rung == "E0":
        rep = run_e0(data, d)
    elif rung == "E1":
        rep = run_e1(data, d)
    elif rung == "E2":
        rep = run_e2(data, d, variant, explicit=days is not None)
    else:
        raise SystemExit(f"rung {rung!r}: E0, E1 or E2 (E3 needs a network slice this package does not have yet)")
    return {**rep, **marked(data, rung)}


# What a rung reads, as `MarketData.synthetic_mark` names it (the same as `markets.backcast`'s).
READS = {"E0": ("prices", "constraints"), "E1": ("prices", "constraints"), "E2": ("results", "prices", "constraints")}


def marked(data: prov.NyisoData, rung: str) -> dict[str, Any]:
    """`synthetic` (the warning `markets.backcast` leads with, or None for real data) and `provenance` (`synthetic`
    true, false, or None when the archive's own check failed, so nobody can tell, with `synthetic_reason`). A world of
    invented data writes `SYNTHETIC` at the archive's root (chatlmp-markets `data.archive_mark`)."""
    from chatlmp_markets.commands.common import synthetic_warning

    state, why = False, None
    try:
        for what in READS[rung]:
            found = data.synthetic_mark(what)
            if found:
                state, why = True, str(found)
                break
    except Exception as e:  # noqa: BLE001 - a broken check must not take the report down, nor read as real
        state, why = None, f"its synthetic_mark() failed: {type(e).__name__}: {e}"
    prov_ = {"synthetic": state, **({"synthetic_reason": why} if why else {})}
    return {"synthetic": None if state is False else synthetic_warning(state, why), "provenance": prov_}


def summary(report: dict) -> dict[str, Any]:
    """A JSON-ready summary of a report (the scoreboard's scores, no frames or report objects), led by what must be
    read first: `synthetic` (the invented-data warning, null for real data), then `ok` (True, False or None: not
    checked) and the reasons."""
    sb = report["scoreboard"]
    return {"synthetic": report.get("synthetic"),
            **{k: report[k] for k in ("market", "rung", "ok", "reasons", "skipped", "report_only", "status")},
            "provenance": report.get("provenance", {}),
            "scores": sb.to_json()["scores"], "bars": sb.to_json()["bars"], "notes": sb.notes,
            "issues": report.get("issues", [])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("rung", choices=("E0", "E1", "E2"))
    ap.add_argument("--root", default=None, help="the recorded-file root (default: the archive env or Chat LMP data)")
    ap.add_argument("--day", action="append", type=dt.date.fromisoformat, default=None)
    ap.add_argument("--variant", default=None)
    a = ap.parse_args(argv)
    rep = run(a.rung, root=a.root, days=a.day, variant=a.variant)
    json.dump(summary(rep), sys.stdout, indent=1, default=str)
    sys.stdout.write("\n")
    return 0 if rep["ok"] is True else 1  # not checked (None) is not passed


if __name__ == "__main__":
    raise SystemExit(main())
