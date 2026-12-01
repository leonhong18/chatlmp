"""Rungs E0 and E1 on synthetic fixtures of every component schema this package models (ERCOT, PJM, MISO, SPP, NYISO,
CAISO, IESO): each passes, and each deliberately broken fixture fails with a reason that says what is wrong."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import schemas as S
from chatlmp_markets.backcast import (HourClassifier, bars_from_ladder, check_e1, e1_spec, ieso_clip_resplit,
                                      score)

MARKETS = list(S.CASES)


def test_every_schema_in_the_design_has_a_fixture():
    assert set(MARKETS) == {"ercot", "pjm", "miso", "spp", "nyiso", "caiso", "ieso"}


@pytest.mark.parametrize("name", MARKETS)
def test_e0_passes(name):
    c = S.case(name)
    r = S.run_e0(c)
    assert r.ok, r.summary()
    assert r.rows == len(c.frame)
    assert r.energy.ok and r.energy.groups == len(c.world.intervals) * len(c.market.areas)
    if c.market.ladder[0].config.get("implied") is None:
        assert r.identity is not None and r.identity.ok
    for a in r.aggregates:
        assert a.status in ("ok", "unpublished"), a  # unpublished: an inner level (ERCOT's hub buses)


@pytest.mark.parametrize("name", MARKETS)
def test_e1_passes_and_recovers_the_network(name):
    c = S.case(name)
    r = S.run_e1(c)
    assert r.ok, r.summary()
    assert r.congestion["scope"] == "held-out" and r.congestion["n"] > 0
    assert r.congestion["p99"] <= 0.05 and r.congestion["median"] <= 0.01
    w = c.world
    sf = r.shift_factors().pivot_table(index="location", columns="constraint", values="sf")
    sf = sf.loc[[x for x in sf.index if x in w.locations]]  # aggregates are weighted sums of these
    truth = pd.DataFrame(w.sf, index=w.locations, columns=w.keys).loc[sf.index, sf.columns]
    if e1_spec(c.market).offset:  # identified relative to the anchor only: ERCOT's reference drift
        anchor = "N00"
        truth = truth - truth.loc[anchor]
        drift = np.array([0.0001, -0.00015, 0.0002])
        assert np.allclose(sf.to_numpy(), truth.to_numpy() - drift[None, :], atol=2e-3)
    else:
        assert np.allclose(sf.to_numpy(), truth.to_numpy(), atol=2e-3)
    if r.loss is not None:
        assert r.loss["p99"] <= 0.05
        ell = r.losses.table().set_index("location").ell
        exp = pd.Series(w.ell, index=w.locations)
        common = [x for x in exp.index if x in ell.index]
        assert np.allclose(ell[common], exp[common], atol=2e-3)
    ro = r.readoff
    assert len(ro) and ro.consistent.all()


def test_ercot_dam_projection_is_exact_where_regression_cannot_identify():
    """The shipped projection reproduces every interval. Its test is out of sample (in sample it cannot
    fail): a projection fitted without the held-out intervals predicts them only as well as the prior does in the
    directions the training intervals leave unpinned, so the noisy prior fails the held-out bars and the true one
    passes them."""
    c, prior = S.ercot_dam_projection()
    e0 = S.run_e0(c)
    assert e0.ok, e0.summary()
    w = c.world

    def table(sf):
        return pd.DataFrame([{"location": loc, "constraint": k, "sf": sf[i, j]} for i, loc in enumerate(w.locations)
                             for j, k in enumerate(w.keys)])

    r = S.run_e1(c, e0, prior=table(prior))
    assert r.method == "projection" and r.fit.exact
    assert r.identifiability.underdetermined and r.fit.pinned == 24
    assert r.congestion["scope"] == "held-out" and r.ok is False
    assert any("congestion: held-out residual" in x for x in r.reasons), r.summary()
    # the projection moves the prior only as far as needed: never farther from the truth than the prior was
    got = r.shift_factors().pivot_table(index="location", columns="constraint", values="sf").loc[w.locations, w.keys]
    assert np.linalg.norm(got.to_numpy() - w.sf) <= np.linalg.norm(prior - w.sf) + 1e-6
    exact = S.run_e1(c, e0, prior=table(w.sf))
    assert exact.ok is True, exact.summary()
    assert exact.congestion["scope"] == "held-out" and exact.congestion["p99"] <= 0.05


@pytest.mark.parametrize("name", list(S.BROKEN))
def test_broken_fixtures_fail_with_a_clear_reason(name):
    c = S.BROKEN[name]()
    e0 = S.run_e0(c)
    if c.rung == "E0":
        assert not e0.ok, f"{name} passed E0"
        assert any(c.expect in r for r in e0.reasons), (c.expect, e0.reasons)
        return
    assert e0.ok, e0.summary()  # an E1 break leaves the decomposition intact
    r = S.run_e1(c, e0)
    assert not r.ok, f"{name} passed E1"
    assert any(c.expect in x for x in r.reasons), (c.expect, r.reasons)


def test_reasons_read_as_sentences():
    r = S.run_e0(S.BROKEN["nyiso-no-sign-adapter"]())
    text = r.summary()
    assert "FAIL" in text and "implied energy" in text and "Marginal Cost Congestion" in text
    r = S.run_e0(S.BROKEN["miso-identity-typo"]())
    assert "N07" in r.reasons[0] and "-0.2500" in r.reasons[0]  # where, and by how much


def test_ieso_clip_and_resplit():
    lmp, pref, loss, cong = ieso_clip_resplit([1990.0, 2050.0, 30.0, 1990.0], [5.0, 20.0, 1.0, 20.0],
                                              [10.0, -10.0, 2.0, 5.0], -100.0, 2000.0)
    assert lmp.tolist() == [2000.0, 2000.0, 33.0, 2000.0]
    assert pref.tolist() == [1990.0, 2000.0, 30.0, 1990.0]
    assert np.allclose(lmp, pref + loss + cong)
    assert cong[0] == 5.0 and loss[0] == 5.0                    # congestion absorbs the clip, same sign
    assert np.isclose(loss[1], 20.0 * 2000 / 2050)              # PRef clipped: loss rescaled with it
    assert cong[3] == 0.0 and loss[3] == 10.0                   # sign would change: congestion 0, rest to loss
    e0 = S.run_e0(S.case("ieso"))
    assert e0.bounds.clipped > 0 and e0.clipped.sum() == e0.bounds.clipped
    assert any("re-split" in n for n in e0.notes)


def test_nyiso_sign_adapter_and_canonical_frame():
    c = S.case("nyiso")
    e0 = S.run_e0(c)
    w = c.world
    canon = e0.canonical[e0.canonical.location.isin(w.locations)]
    piv = canon.pivot_table(index="interval_end", columns="location", values="congestion")
    assert np.allclose(piv[w.locations].to_numpy(), w.congestion(), atol=0.006)  # canonical = γC = −posted
    lam = e0.energy_series.set_index("interval_end").energy
    assert np.allclose(lam.to_numpy(), w.lam["A"], atol=0.02)  # λ_R, implied


def test_caiso_energy_is_per_area():
    e0 = S.run_e0(S.case("caiso"))
    series = e0.energy_series
    assert set(series.area) == {"CISO", "PACW"} and len(series) == 96


def test_scoreboard_by_rung_and_hour_class():
    c = S.case("miso")
    e0 = S.run_e0(c)
    e1 = S.run_e1(c, e0)
    binding = {t: int((c.world.mu[i] > 0).sum()) for i, t in enumerate(c.world.intervals)}
    clf = HourClassifier(base="EST", scarcity_price=55.0)
    frame = pd.concat([e0.rows_for_scoreboard(clf, binding), e1.rows_for_scoreboard(clf, binding)])
    assert set(frame.rung) == {"E0", "E1"} and set(frame.hour_class) <= {"uncongested", "normal", "peak", "scarcity"}
    m = c.market
    from dataclasses import replace

    from chatlmp_markets.model import Rung
    ladder = (Rung("E0", "m", "b", config={"bars": {"identity": {"stat": "max", "le": 0.02, "min_n": 100}}}),
              Rung("E1", "m", "b", config={"bars": {"congestion_*": {"stat": "p99", "le": 0.05},
                                                     "loss_heldout": {"stat": "median", "le": 1e-9}}}))
    sb = score(frame, "miso", bars_from_ladder(replace(m, ladder=ladder)))
    assert sb.stat("E0", "identity", "all", "max") <= 0.02
    assert [b.ok for b in sb.bars] == [True, True, False]
    assert "E1 loss_heldout: median" in sb.reasons[0]
    md = sb.to_markdown()
    assert "| E0 | identity | uncongested |" in md and "FAIL" in md
    js = sb.to_json()
    assert js["ok"] is False and {r["hour_class"] for r in js["scores"]} >= {"all", "uncongested"}


def test_hour_classes():
    import datetime as dt

    clf = HourClassifier(base="CPT", scarcity_price=1000.0, flagged=((dt.date(2025, 12, 20), dt.date(2026, 1, 10)),))
    t = dt.datetime(2026, 1, 5, 20, tzinfo=dt.timezone.utc)  # 14:00 CST Monday, hour ending 14
    assert clf.classify(t, binding=1) == "flagged"
    t = dt.datetime(2026, 2, 2, 20, tzinfo=dt.timezone.utc)
    assert clf.classify(t, binding=0) == "uncongested"
    assert clf.classify(t, binding=2) == "peak"
    assert clf.classify(t, binding=2, energy=1500.0) == "scarcity"
    assert clf.classify(t, binding=2, penalty_priced=True) == "scarcity"
    assert clf.classify(dt.datetime(2026, 2, 2, 9, tzinfo=dt.timezone.utc), binding=1) == "normal"  # 03:00 CST
    assert clf.classify(dt.datetime(2026, 2, 7, 20, tzinfo=dt.timezone.utc), binding=1) == "normal"  # Saturday
    assert HourClassifier.from_config({"flagged": [["2025-12-20", "2026-01-10"]], "base": "CPT"}).is_flagged(
        dt.date(2026, 1, 1))
