"""Rungs E0, E1 and E2 end to end, from SPP-format files to a scoreboard, on a synthetic world with known answers
(tests/fixtures/spp_world.py), and through the real CLI (`chatlmp markets backcast --market spp`).

On the user's own files each rung is a scored test that skips with its reason when the data is absent (below): the bars
that follow from a published rule are hard there. On synthetic fixtures the assertion is the known answer."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from datetime import date

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
import spp_world as W  # noqa: E402

from chatlmp_markets.backcast import MaskedError, recovery  # noqa: E402
from chatlmp_markets.backcast.commitment import infer_commitment  # noqa: E402
from chatlmp_markets.backcast.masked import SupplyMap  # noqa: E402
from chatlmp_spp.backcast import ladder as lad, run  # noqa: E402
from chatlmp_spp.backcast.data import SppData  # noqa: E402
from chatlmp_spp.backcast.e2 import AREAS, SppE2Source  # noqa: E402
from chatlmp_spp.commands import facts  # noqa: E402
from chatlmp_spp.market import build, on  # noqa: E402
from conftest import PLUGINS, SANDBOX, sandbox_env  # noqa: E402

CLI = Path(sys.executable).with_name("chatlmp")
DAY = W.DAYS[0]


@pytest.fixture(scope="session")
def world() -> W.World:
    root = SANDBOX / "ladder-world"
    return W.build(root)


@pytest.fixture
def data(world, monkeypatch) -> SppData:
    monkeypatch.setenv(FILES_ENV, str(world.root))
    return SppData()


FILES_ENV = "CHATLMP_SPP_FILES"


# ---- the ladder config -------------------------------------------------------------------------------------------
def test_the_ladder_says_which_bars_are_hard():
    m = build(DAY)
    e0, e1, e2 = {r.id: r for r in m.ladder}["E0"], {r.id: r for r in m.ladder}["E1"], {r.id: r for r in m.ladder}["E2"]
    # only the published rules are hard; the hubs are recomputed and listed, report-only (no measured hub bar ships)
    assert set(e0.config["bars"]) == {"identity", "energy"}
    assert e0.config["aggregates_report_only"] is True and lad.HUB_RESIDUAL == {}
    assert all(set(s["bars"]) == {"identity", "energy"} for s in e0.config["extra_sources"])
    assert "hard" in e0.bar and "inferred" in e1.bar and "inferred" in e2.bar
    assert "bars" not in e1.config and "bars" not in e2.config  # inferred targets never fail a run
    assert e2.config["report_only"]["lambda:SWPP"]["status"] == "inferred"
    # E1's report-only targets use the shared switch, not bars that cannot fail
    assert list(e1.config["report_only"]) == ["congestion", "losses"]
    assert not any(k.startswith(("congestion_", "loss_")) for k in e1.config)
    # E0 checks a day's coverage at each source's own interval length (a file cut to a few intervals fails)
    assert {s["source"]: s["interval_minutes"] for s in (*e0.config["sources"], *e0.config["extra_sources"])} == {
        "da_lmp_by_location": 60, "da_lmp_by_bus": 60, "rtbm_lmp_by_location": 5, "rtbm_lmp_by_bus": 5}
    # A hard bar follows from a published rule; everything else is an inferred target, report-only. No bar is a figure
    # measured on SPP's files, and none claims to be.
    status = {b.metric: (b.status, b.hard) for b in lad.bar_status("E0")}
    assert status == {"identity": ("rule", True), "energy": ("rule", True), "aggregate:*": ("inferred", False)}
    assert "verified" not in e0.bar and "measured on" not in e0.bar and "report-only" in e0.bar
    assert all(b.status == "inferred" and not b.hard for b in lad.bar_status("E1") + lad.bar_status("E2"))
    assert all(b.le is None or b.status == "inferred" for b in lad.BAR_STATUS)
    assert m.ladder[0].config["classifier"]["base"] == "CPT"


# ---- E0 ----------------------------------------------------------------------------------------------------------
def test_e0_known_answer_every_row_and_hub_recomputes(world, data):
    b = run.scoreboard("E0", days=[DAY], data=data)
    assert b.ok is True, b.reasons
    assert b.stat("E0", "identity", stat="max") <= lad.identity_bar(_reader()) + 1e-12
    for hub in W.HUB:
        assert b.stat("E0", f"aggregate:{hub}", stat="max") <= 0.003


def _reader():
    from chatlmp_spp.tables import Reader

    return Reader(DAY)


def test_e0_and_e1_score_every_price_source_including_rtbm(world, data):
    for source in lad.PRICE_SOURCES:
        b = run.scoreboard("E0", days=[DAY], source=source, data=data)
        assert b.ok is True, (source, b.reasons)
    # the same world in five-minute RTBM files: E1 regresses over 288 intervals and recovers the same factors
    rt = run.scoreboard("E1", days=[DAY], source="rtbm_lmp_by_bus", data=data)
    assert rt.stat("E1", "congestion_heldout", stat="median") <= 1e-3


def test_days_the_market_cannot_build_are_not_offered(world, data, tmp_path):
    import shutil

    root = tmp_path / "w"
    shutil.copytree(world.root, root)
    p = root / "da" / "DA-LMP-SL-202606010100.csv"  # the tables build nothing before 2026-11-07
    shutil.copy(next(root.glob("da/DA-LMP-SL-*.csv")), p)
    assert p.name.endswith(".csv") and date(2026, 6, 1) not in SppData(str(root)).price_days()


def test_e0_finds_one_mec_per_area_and_never_a_single_spp_price(world, data):
    m = on(DAY)
    from chatlmp_markets.backcast import check_e0, e0_spec

    rep = check_e0(m, e0_spec(m), data.prices(DAY).frame, aggregates=data.aggregates(DAY))
    series = rep.energy_series
    assert set(series["area"]) == {"SWPP", "SWPW"}
    # the world's tie binds in some hours, so the two energy prices must differ there and only there
    by = series.pivot(index="interval_end", columns="area", values="energy")
    bound = sum(abs(h.flow) >= W.TIE_LIMIT - 1e-6 for h in world.hours[DAY])
    assert 0 < int((abs(by["SWPP"] - by["SWPW"]) > 1e-3).sum()) <= bound


def test_e0_rejects_a_broken_identity(world, data):
    frame = data.prices(DAY).frame.copy()
    m = on(DAY)
    frame.loc[0, "MEC"] = frame.loc[0, "MEC"] + 1.0
    from chatlmp_markets.backcast import check_e0, e0_spec

    rep = check_e0(m, e0_spec(m), frame)
    assert not rep.ok and "identity" in " ".join(rep.reasons)


# ---- E1 ----------------------------------------------------------------------------------------------------------
def test_e1_known_answer_recovers_the_shift_and_loss_factors(world, data):
    from chatlmp_markets.backcast import check_e0, check_e1, e0_spec, e1_spec

    m = on(DAY)
    rep = check_e0(m, e0_spec(m), data.prices(DAY).frame, aggregates=data.aggregates(DAY))
    cons = data.constraints(DAY).frame
    e1 = check_e1(m, e1_spec(m), rep, cons)
    assert e1.reasons == ()
    sf = e1.shift_factors()
    names = {n: i for i, n in enumerate(W.CONSTRAINTS)}
    wrong = []
    for r in sf.itertuples():
        name = r.constraint.split("|")[0]
        loc = r.location
        if loc in W.SF:
            if abs(r.sf - W.SF[loc][names[name]]) > 1e-3:
                wrong.append((loc, r.constraint, r.sf))
    assert wrong == []
    assert e1.congestion["median"] <= 1e-3 and e1.loss["median"] <= 2e-4
    loss = dict(zip(e1.losses.locations, e1.losses.ell))
    for bus, l in W.MLSF.items():
        assert abs(loss[bus] - l) <= 1e-3


def test_e1_scoreboard_has_no_hard_bars(world, data):
    """No bar and a report-only check: "not checked" (None), never a pass."""
    b = run.scoreboard("E1", days=[DAY], data=data)
    assert b.bars == [] and b.ok is None and b.reasons == []
    assert b.stat("E1", "congestion_heldout", stat="median") <= 1e-3
    assert any("report-only" in n for n in b.notes), b.notes  # the shared check says its scores are report-only


def test_e1_reports_residuals_above_the_shared_default_bars_without_failing(world, data):
    """E1 is report-only. Residuals above the shared check's default bars would make `markets backcast` say `ok: false`
    under those defaults; this noisy day fails under them, so this holds `report_only` and not a quiet world."""
    from dataclasses import replace

    import numpy as np

    from chatlmp_markets.backcast import check_e0, check_e1, e0_spec, e1_spec

    m = on(DAY)
    frame = data.prices(DAY).frame.copy()
    rng = np.random.default_rng(11)
    for column in ("MLC", "MCC"):
        noise = rng.normal(0, 2.0, len(frame)).round(4)
        frame[column] += noise
        frame["LMP"] += noise
    rep = check_e0(m, e0_spec(m), frame, aggregates=data.aggregates(DAY))
    cons = data.constraints(DAY).frame
    spec = e1_spec(m)

    reported = check_e1(m, spec, rep, cons)
    assert reported.reasons == () and reported.ok is None  # not checked, never a pass
    assert reported.congestion["median"] > 0.01 and reported.loss["median"] > 0.01
    assert {n.split(":")[0] for n in reported.notes if "report-only" in n} == {"congestion", "losses"}

    defaults = replace(spec, report_only=(), congestion_median=0.01, congestion_p99=0.05, loss_median=0.01, loss_p99=0.05)
    assert {r.split(":")[0] for r in check_e1(m, defaults, rep, cons).reasons} == {"congestion", "losses"}


# ---- VRL marking -------------------------------------------------------------------------------------------------
def test_vrl_priced_constraints_are_marked_and_their_hours_are_scarcity(world, data):
    cons = data.constraints(DAY).frame
    vrl = cons[cons["penalty_priced"]]
    assert list(vrl["shadow_price"]) == [-1500.0]  # posted as a negative number
    assert set(cons[cons["constraint"].str.startswith(W.CONSTRAINTS[2])]["penalty_class"]) == {"operating_m2m"}
    board = run.scoreboard("E0", days=[DAY], data=data)
    assert "scarcity" in set(board.table["hour_class"])
    lib = run.constraint_library([DAY], process="da", data=data)
    assert lib.marks[cons[cons["penalty_priced"]].iloc[0]["constraint"]]["vrl_bindings"] == 1
    assert 0 < next(v for k, v in lib.vrl_priced().items() if k.startswith(W.CONSTRAINTS[0])) < 1
    assert any(m["m2m"] for m in lib.marks.values())


def test_an_m2m_flowgate_at_1500_is_not_called_a_vrl(world, data):
    from chatlmp_spp.rules import vrl
    from chatlmp_spp.tables import Reader

    assert vrl.is_vrl_priced(1500.0, Reader(DAY)) is True
    assert vrl.is_vrl_priced(1500.0, Reader(DAY), m2m=True) is False
    assert vrl.is_vrl_priced(12.0, Reader(DAY)) is False


# ---- E2 ----------------------------------------------------------------------------------------------------------
def test_e2_two_areas_and_placement(world, data):
    src = SppE2Source(str(world.root))
    stack = src.masked(DAY)
    assert all(o.area is None and o.virtual is False for o in stack.offers)  # no unit, area or location on a code
    assert len({o.code for o in stack.offers}) == len(world.codes)
    sup = SupplyMap.of(AREAS, src.placement(DAY), stack)
    assert not sup.pooled and sup.mode(stack) == "placed"
    assert set(dict(src.placement(DAY).shares)) == set(AREAS)
    assert {r.id for r in src.hour(DAY, 8).areas} == set(AREAS)  # two balances, so two energy prices


def test_e2_refuses_to_pool_the_areas(tmp_path, world):
    import shutil

    root = tmp_path / "w"
    shutil.copytree(world.root, root)
    (root / "spp-fleet.csv").write_text("id,source,capacity_mw,area,status\nu1,eia860,100,SWPP,operating\n")
    src = SppE2Source(str(root))
    with pytest.raises(MaskedError, match="both balancing areas"):
        src.placement(DAY)
    (root / "spp-fleet.csv").unlink()
    assert DAY not in src.days() and "fleet" in src.missing(DAY)
    assert src.inputs_key(DAY) is None


@pytest.mark.parametrize("text, refused", [
    ("id,source,capacity_mw,area,status,rcode\nu1,eia860,100,SWPP,operating,1_ABC123\n"
     "u2,eia860,50,SWPW,operating,1_DEF456\n", "rcode"),
    ("id,source,capacity_mw,area,status\n1_ABC123,eia860,100,SWPP,operating\nu2,eia860,50,SWPW,operating\n", "1_ABC123"),
])
def test_e2_refuses_a_fleet_that_carries_a_masked_code(tmp_path, world, text, refused):
    """SPP's part of the masked-offer guards (the shared ones are chatlmp-markets'). `read_fleet` read five named columns and ignored every
    other, so a fleet file carrying a masked offer code beside each unit (`rcode`), or keyed by one, was read without a
    word: the first step of joining codes to units, which the package never does. A column it does not read, or an id in the masked code
    shape (`config.MASKED_CODE`), now refuses the fleet, naming it."""
    import shutil

    root = tmp_path / "w"
    shutil.copytree(world.root, root)
    (root / "spp-fleet.csv").write_text(text)
    with pytest.raises(MaskedError, match=refused):
        SppE2Source(str(root)).placement(DAY)


def test_e2_known_answer_mec_per_area_and_aggregates_by_hour_class(world, data):
    b = run.scoreboard("E2", days=[DAY], data=data)
    assert b.ok is None and b.reasons == [], b.reasons  # no hard bars: not checked, and nothing failed
    table = b.table
    classes = set(table[table.metric == "lambda:SWPP"]["hour_class"])
    assert {"uncongested", "normal", "peak", "scarcity"} <= classes  # both days are weekdays, one hour VRL-priced
    for area in AREAS:
        assert b.stat("E2", f"lambda:{area}", stat="max") <= 0.01  # the known answer, to the cent
    # the package entry names the metrics as `markets backcast` does: generation is an identity of the plate's inputs
    # (balance:), capacity and reserves are what the commitment was fitted to (fitted:)
    metrics = set(table["metric"])
    assert {"balance:generation:SWPP", "fitted:capacity_available:SWPP", "net_interchange:SWPP",
            "fitted:reserves:regup:SWPP"} <= metrics
    assert not any(m.startswith(("generation:", "capacity_available:", "reserves:")) for m in metrics), metrics
    # Known answers, not `is not None`. The plate fixes each area's demand and non-tie interchange from the
    # published row and moves only the DC tie within its room, so the modelled net interchange misses the published NSI
    # by exactly the tie's move, which is also the generation miss (generation = fixed demand + net interchange): at most
    # ~32 MW an hour in this world (median ~11). A sign or unit error in the published NSI, or one read as 0,
    # breaks both: the first hour's NSI alone is 63.3 MW.
    for area in AREAS:
        for stat in ("median", "max"):
            ni, gen = (b.stat("E2", f"{m}:{area}", stat=stat) for m in ("net_interchange", "balance:generation"))
            assert ni is not None and abs(ni - gen) <= 0.1, (area, stat, ni, gen)
        assert b.stat("E2", f"net_interchange:{area}", stat="max") <= 40.0
        # the world's cleared reserves are what the inference fits, so every product's miss is 0 MW
        for product in ("regup", "regdn", "spin", "supp", "ramp_up", "ramp_dn", "uncertainty"):
            assert b.stat("E2", f"fitted:reserves:{product}:{area}", stat="max") <= 0.01, (product, area)
    assert b.stat("E2", "fitted:capacity_available:SWPP", stat="median") <= 0.03 * 11000  # within 3% of a ~11 GW fleet
    assert b.stat("E2", "lambda:SWPP", "scarcity", "n") == 1  # the VRL hour


def test_e2_inference_recovers_the_commitment(world):
    src = SppE2Source(str(world.root))
    stack = src.masked(DAY)
    sup = SupplyMap.of(AREAS, src.placement(DAY), stack)
    inferred = infer_commitment(stack, src.aggregates(DAY), sup, products=src.hour(DAY, 1).products)
    rec = recovery(inferred, world.truth[DAY], stack)
    assert rec.agreement >= 0.75  # the shared method's stated tolerance for curves only
    assert rec.capacity_max <= 0.035 * sum(c.cap for c in world.codes)


def test_e2_inference_beats_the_all_on_control_on_capacity(world, data):
    from chatlmp_markets.backcast import Harness, ResultStore, from_rows, score

    model = data.hour_model()
    day = W.DAYS[1]
    store = ResultStore(SANDBOX / "ladder-e2-control", **dict(data.store_layout()))
    h = Harness(model, store)
    inferred, control = (h.run({day: list(model.hours(day))}, v) for v in ("inferred", "all_on"))
    good = score(from_rows(inferred, "E2", model.scored_metrics()), "spp").stat("E2", "capacity_available:SWPP", stat="median")
    crude = score(from_rows(control, "E2", model.scored_metrics()), "spp").stat("E2", "capacity_available:SWPP", stat="median")
    assert crude > 500.0 and good < 0.1 * crude


# ---- the real CLI ------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def cli_env(tmp_path_factory, request):
    world: W.World = request.getfixturevalue("world")
    data_dir = str(SANDBOX / "ladder-cli")
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(world.root), CHATLMP_DATA=data_dir)


def op(env, *args, timeout=300):
    p = subprocess.run([str(CLI), *args], env=env, capture_output=True, text=True, timeout=timeout)
    assert p.returncode == 0, p.stdout[:2000] + p.stderr[-2000:]
    return json.loads(p.stdout)


@pytest.mark.parametrize("rung", ["E0", "E1"])
def test_markets_backcast_runs_each_price_rung(cli_env, rung):
    d = op(cli_env, "markets", "backcast", "--market", "spp", "--rung", rung, "--days", "2", "--wait-s", "300")
    body = d.get("result", d)
    assert body["market"] == "spp" and body["rung"] == rung and len(body["days"]) == 2 and body["reasons"] == []
    assert (rung == "E0") == bool(body["bars"])  # E0's bars are hard, E1's inferred target is report-only
    assert body["ok"] is (True if rung == "E0" else None)  # report-only E1 is "not checked", never a pass


def test_markets_backcast_runs_e2_and_refuses_without_the_files(cli_env):
    d = op(cli_env, "markets", "backcast", "--market", "spp", "--rung", "E2", "--days", "1", "--wait-s", "300")
    body = d.get("result", d)
    assert body["rung"] == "E2" and body["days"] and body["variant"] == "inferred"
    metrics = {s["metric"] for s in body["scores"]}
    # capacity is what the commitment was fitted to, so the op scores it as fitted:; generation is a balance check
    assert {"lambda:SWPP", "lambda:SWPW", "fitted:capacity_available:SWPP", "balance:generation:SWPP"} <= metrics
    assert body["ok"] is None and body["reasons"] == []  # no E2 bar: not checked, never a pass
    assert any(facts.BALANCE_NOTE in n for n in body.get("market_notes") or d.get("market_notes") or []), d
    # no files folder: point the default ($CHATLMP_DATA/spp/files) at an empty data folder
    env = {**{k: v for k, v in cli_env.items() if k != FILES_ENV}, "CHATLMP_DATA": str(SANDBOX / "ladder-cli-empty")}
    p = subprocess.run([str(CLI), "markets", "backcast", "--market", "spp", "--rung", "E2"], env=env, capture_output=True,
                       text=True, timeout=120)
    assert p.returncode == 4 and FILES_ENV in p.stdout and "spp-fleet.csv" in p.stdout  # refused with the reason


def _flip_sign(world, root: Path, kind: str, name: str) -> int:
    """A copy of the world with every `kind` row of constraint `name` posting the other sign; the rows flipped."""
    import csv
    import shutil

    shutil.copytree(world.root, root)
    bc = root / "da" / f"DA-BC-{DAY.strftime('%Y%m%d')}0100.csv"
    rows = list(csv.reader(bc.open(newline="")))
    head = rows[0]
    flipped = 0
    for row in rows[1:]:
        if row[head.index("Constraint Type")] == kind and row[head.index("Constraint Name")] == name:
            row[head.index("Shadow Price")] = f"{-float(row[head.index('Shadow Price')]):.4f}"
            flipped += 1
    with bc.open("w", newline="") as f:
        csv.writer(f).writerows(rows)
    return flipped


def test_market_area_rows_of_either_sign_stay_in_the_fit_without_failing_e1(world, tmp_path):
    """SPP posts flowgate (FG) shadow prices negative, while a market-area (MA) constraint may post either sign. Without
    the shared `either_sign` column, E1 would call them negative canonical shadow prices and advise `shadow_sign=-1`,
    which SPP already uses (flipping it breaks every flowgate row); the only lever, `sign_bearing=false`, drops the rows
    from the fit and biases the flowgate shift factors. `SppData.constraints` marks MA and MCE rows `either_sign`: they
    stay in the fit and skip only the sign test. Here one MA constraint of the world posts positive, through `markets sf`
    and `markets backcast --rung E1`."""
    root = tmp_path / "ma-world"
    assert _flip_sign(world, root, "MA", W.CONSTRAINTS[1])
    cons = SppData(str(root)).constraints(DAY).frame
    assert set(cons.loc[cons["either_sign"], "type"]) == {"MA"} and not cons.loc[cons["type"] == "FG", "either_sign"].any()
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(root), CHATLMP_DATA=str(tmp_path / "data"))
    sf = op(env, "markets", "sf", "--market", "spp", "--day", DAY.isoformat(), "--limit", "50")
    body = sf.get("result", sf)
    assert not any("negative canonical" in r or "shadow_sign=-1" in r for r in body["reasons"]), body["reasons"]
    assert any("kept in the fit" in n for n in body["notes"]), body["notes"]  # said, not silent
    assert any(c["constraint"].startswith(W.CONSTRAINTS[1]) for c in body["constraints"]), "the MA rows left the fit"
    bc = op(env, "markets", "backcast", "--market", "spp", "--rung", "E1", "--days", "1", "--wait-s", "300")
    bc = bc.get("result", bc)
    assert bc["reasons"] == [] and bc["ok"] is None, bc["reasons"]  # report-only E1: not checked, and nothing failed
    assert lad.SHADOW_SIGN == -1 and on(DAY).ladder[1].config["shadow_sign"] == -1
    assert not hasattr(facts, "SHADOW_SIGN_NOTE")  # the interim note telling agents to ignore the advice is gone


def test_a_flowgate_row_of_the_wrong_sign_still_fails_e1(world, tmp_path):
    """`either_sign` covers MA and MCE rows only: a flowgate (FG) row posting positive is still a sign fault."""
    root = tmp_path / "fg-world"
    assert _flip_sign(world, root, "FG", W.CONSTRAINTS[2])  # the world's one FG constraint
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(root), CHATLMP_DATA=str(tmp_path / "data"))
    sf = op(env, "markets", "sf", "--market", "spp", "--day", DAY.isoformat(), "--limit", "3")
    body = sf.get("result", sf)
    assert body["ok"] is False and any("negative canonical" in r for r in body["reasons"]), body["reasons"]


def test_markets_decompose_reads_a_settlement_day(cli_env):
    d = op(cli_env, "markets", "decompose", "--market", "spp", "--day", DAY.isoformat(), "--limit", "3")
    assert d["market"] == "spp"
    assert d["ok"] is True and d["reasons"] == [] and d["identity"]["failures"] == 0


# ---- the user's own days -----------------------------------------------------------------------------------------
RECORDED_ENV = "CHATLMP_SPP_RECORDED"
SKIP = (f"no SPP files of your own: set {RECORDED_ENV} to a folder of SPP files you downloaded from SPP's public "
        "portal (nothing here fetches them)")


def recorded() -> SppData:
    root = os.environ.get(RECORDED_ENV, "").strip()
    if not root:
        pytest.skip(SKIP)
    return SppData(root)


def test_e0_on_recorded_days_meets_the_e0_bars():
    d = recorded()
    b = run.scoreboard("E0", data=d)
    assert b.ok is True, b.reasons


def test_e1_on_recorded_days_is_reported():
    d = recorded()
    b = run.scoreboard("E1", data=d)
    assert b.ok is None and b.reasons == [], b.reasons  # report-only: not checked, and nothing failed
    assert b.stat("E1", "congestion_heldout", stat="median") is not None


def test_e2_on_recorded_days_is_scored_against_published_aggregates():
    d = recorded()
    b = run.scoreboard("E2", data=d)
    # report-only, so never a pass; a real day may have hours whose cleared reserves exceed the committed headroom
    # (a failed solve, a reason: `backcast/e2.py`'s docstring, "Reserves"), so False is a possible honest answer here
    assert b.ok is not True, b.reasons
    assert b.stat("E2", "lambda:SWPP", stat="median") is not None
