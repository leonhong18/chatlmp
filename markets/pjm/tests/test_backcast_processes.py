"""The back-cast on the joined chatlmp-markets (interface version 3), proven where an agent meets it: `markets backcast
--market pjm` and `markets params` as processes, and `runner.rung` and the E2 model in process. Each case edits a copy of
the synthetic world (`fixtures/backcast_world.py`, invented values in PJM's layouts) and states what it reproduces.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

import backcast_world as world  # noqa: E402
from chatlmp_markets.backcast import E1Spec, Harness, ResultStore, e1_spec  # noqa: E402

from chatlmp_pjm import market as pm  # noqa: E402
from chatlmp_pjm.backcast import ladder, runner  # noqa: E402
from chatlmp_pjm.backcast.e2 import PjmE2Model, PjmE2Source  # noqa: E402
from chatlmp_pjm.backcast.provider import ARCHIVE_ENV, RESULTS_ENV, PjmData  # noqa: E402

from conftest import PLUGINS, sandbox_env  # noqa: E402

DAY = world.DAYS[0]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("world")
    world.write(root)
    return root


def _copy(base: Path, tmp_path: Path) -> Path:
    root = tmp_path / "w"
    shutil.copytree(base, root)
    return root


def _edit(path: Path, edit) -> None:
    """Rewrite a CSV through `edit(header, rows) -> rows` (rows are lists of cells)."""
    rows = list(csv.reader(io.StringIO(path.read_text())))
    head, body = rows[0], rows[1:]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows([head, *edit(head, body)])
    path.write_text(buf.getvalue())


def _ept_hour(cells, head) -> tuple[str, int]:
    """(EPT date as written, EPT hour beginning) of a Data Miner row."""
    col = "bid_datetime_beginning_ept" if "bid_datetime_beginning_ept" in head else "datetime_beginning_ept"
    d, t, ampm = cells[head.index(col)].split(" ")
    h = int(t.split(":")[0]) % 12 + (12 if ampm == "PM" else 0)
    return d, h


def _cli(env, *args) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=300)
    try:
        doc = json.loads(p.stdout)
    except ValueError:
        raise AssertionError((p.returncode, p.stdout[-2000:], p.stderr[-2000:])) from None
    return p.returncode, doc.get("result", doc)


def _env(root: Path, tmp_path: Path) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(root), RESULTS_ENV: str(tmp_path / "res")})


def _e2(root: Path, tmp_path: Path, days: int = 1):
    return _cli(_env(root, tmp_path), "markets", "backcast", "--market", "pjm", "--rung", "E2", "--start",
                DAY.isoformat(), "--days", str(days))


DAY_EPT = f"{DAY.month}/{DAY.day}/{DAY.year}"


# ---- runner.rung folds each day's own reasons into its verdict ----------------------------------------------------------
def test_runner_rung_fails_a_day_whose_e0_check_fails(base, tmp_path):
    """A $5 error in one pnode's published LMP on the first day breaks E0's identity there; the in-process
    verdict used to be the scoreboard's alone (no hard bar: True), so a caller saw a pass on wrong prices."""
    root = _copy(base, tmp_path)

    def wrong(head, rows):
        i = head.index("total_lmp_da")
        r = next(r for r in rows if _ept_hour(r, head) == (DAY_EPT, 10))
        r[i] = f"{float(r[i]) + 5:.2f}"
        return rows

    _edit(root / "da_hrl_lmps.csv", wrong)
    rep = runner.rung("E0", [DAY], data=PjmData(root))
    assert rep.ok is False, (rep.reasons, rep.scoreboard.ok)
    assert rep.reasons and rep.reasons[0].startswith(f"{DAY}: ") and "identity" in rep.reasons[0]


def test_runner_rung_is_not_checked_when_nothing_was_enforced(base, tmp_path, monkeypatch):
    """With interface v3: E2 has no check of its own and no hard PJM bar, so the verdict is None, never True."""
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    rep = runner.rung("E2", [DAY], data=PjmData(base))
    assert rep.ok is None and rep.reasons == []


# ---- E1's residual bars are enforced, and said to be -----------------------------------------------------------------
def _noisy(base: Path, tmp_path: Path) -> Path:
    """A copy whose first pnode's congestion (and LMP, so E0 still decomposes) is off by +-$0.50, alternating by hour:
    no shift factor reproduces it."""
    root = _copy(base, tmp_path)
    first = world.PNODES[0][0]

    def noise(head, rows):
        c, t, p = head.index("congestion_price_da"), head.index("total_lmp_da"), head.index("pnode_id")
        for r in rows:
            if int(r[p]) == first:
                s = 0.5 if _ept_hour(r, head)[1] % 2 else -0.5
                r[c] = f"{float(r[c]) + s:.2f}"
                r[t] = f"{float(r[t]) + s:.2f}"
        return rows

    _edit(root / "da_hrl_lmps.csv", noise)
    return root


def test_pjm_e1_enforces_its_residual_bars_and_says_so(base, tmp_path):
    """"Report-only" means one thing, `E1Spec.report_only` (scored, never a reason). PJM's E1
    rung said "report-only" while the shared check failed days on its residual bars; it does not set `report_only`, so
    its bars are enforced, their values are the E1 targets', and the rung's text says so. A congestion residual of
    $0.50 at one pnode fails E1 through the CLI (and in process)."""
    spec = e1_spec(pm.MARKET)
    assert spec.report_only == ()
    assert (spec.congestion_median, spec.congestion_p99, spec.loss_median, spec.loss_p99) == (0.01, 0.05, 0.01, 0.05)
    e1 = next(r for r in pm.MARKET.ladder if r.id == "E1")
    assert "enforced" in e1.bar and "fails a day" in e1.bar
    root = _noisy(base, tmp_path)
    code, res = _cli(_env(root, tmp_path), "markets", "backcast", "--market", "pjm", "--rung", "E1", "--start",
                     DAY.isoformat(), "--days", "1")
    assert res["ok"] is False and any("congestion" in r for r in res["reasons"]), res
    assert runner.rung("E1", [DAY], data=PjmData(root)).ok is False


# ---- E2 on an empty folder is refused like E0 and E1 ---------------------------------------------------------------------
def test_e2_on_an_archive_without_its_feeds_is_refused_naming_them(tmp_path):
    """E0 and E1 refuse a folder with no prices (exit 4); E2 must too, naming the feeds, never answer exit 0 on nothing."""
    (tmp_path / "empty").mkdir()
    code, res = _e2(tmp_path / "empty", tmp_path)
    assert code == 4, res
    msg = res["error"]["message"]
    assert res["error"]["code"] == "unavailable" and all(f in msg for f in ("energy_market_offers", "hrl_dmd_bids"))


# ---- no constraint report is not "nothing bound" -----------------------------------------------------------------------
def test_a_day_without_its_constraint_report_is_not_scored_as_uncongested(base, tmp_path):
    """With `da_marginal_value` not exported, every hour read as "uncongested" (binding = 0) and E2's target
    class took congested hours. Now each hour lacks an input: not cleared, named in one reason, left out of the scores."""
    root = _copy(base, tmp_path)
    (root / "da_marginal_value.csv").unlink()
    code, res = _e2(root, tmp_path)
    assert res["ok"] is False
    assert any("24 of 24 hours have a missing input" in r and "constraints" in r for r in res["reasons"]), res["reasons"]
    assert not any(s.get("hour_class") == "uncongested" and s.get("n") for s in res["scores"]), res["scores"]


# ---- nested demand rows are never summed ------------------------------------------------------------------------------
def test_a_blank_rto_demand_with_region_and_zone_rows_is_missing_not_doubled(base, tmp_path):
    """Hour 16 (3 PM EPT): the RTO cell blank, a region and a zone row each holding the RTO's MW. Summing every
    area cleared twice the demand (lam:PJM far off, published generation doubled); the hour now lacks its demand."""
    root = _copy(base, tmp_path)

    def nest(head, rows):
        out = []
        v = head.index("hrly_da_demand_bid")
        for r in rows:
            if _ept_hour(r, head) == (f"{DAY_EPT}", 15) and r[head.index("area")] == "PJM_RTO":
                mw = r[v]
                out += [[*r[:v], ""], [*r[:2], "MID_ATLANTIC", mw], [*r[:2], "PECO", mw]]
            else:
                out.append(r)
        return out

    _edit(root / "hrl_dmd_bids.csv", nest)
    source = PjmE2Source(PjmData(root))
    inp = source.hour(DAY, 16)
    assert inp.demand == {} and any(m.startswith("demand:PJM") for m in inp.missing), inp
    code, res = _e2(root, tmp_path)
    assert any("1 of 24 hours have a missing input" in r and "demand:PJM" in r for r in res["reasons"]), res["reasons"]


# ---- a blank economic minimum is not 0 MW ------------------------------------------------------------------------------------
def test_a_blank_economic_minimum_makes_the_hour_lack_an_input(base, tmp_path):
    """One offer's avg_ecomin blank in hour 10 (its min and max differ): taken as 0 MW, the unit could run below
    its minimum. Now the hour lacks an input; where min_ecomin = max_ecomin the average is that value."""
    root = _copy(base, tmp_path)

    def blank(head, rows):
        a, lo, hi = head.index("avg_ecomin"), head.index("min_ecomin"), head.index("max_ecomin")
        done = set()
        for r in rows:
            d, h = _ept_hour(r, head)
            if d == DAY_EPT and h == 9 and float(r[a] or 0) > 0 and "blank" not in done:
                r[a], r[lo], r[hi] = "", "100", "200"
                done.add("blank")
            elif d == DAY_EPT and h == 11 and float(r[a] or 0) > 0 and "equal" not in done:
                r[a] = ""  # min and max equal: the average is known
                done.add("equal")
        assert done == {"blank", "equal"}
        return rows

    _edit(root / "energy_market_offers.csv", blank)
    source = PjmE2Source(PjmData(root))
    assert any(m.startswith("eco_min:") for m in source.hour(DAY, 10).missing)
    assert not source.hour(DAY, 12).missing
    assert all(o.eco_min is not None and o.eco_min > 0 for o in source.masked(DAY).at(12) if o.code.endswith("0001"))
    code, res = _e2(root, tmp_path)
    assert any("1 of 24 hours have a missing input" in r and "eco_min" in r for r in res["reasons"]), res["reasons"]


# ---- hour labels are the day's hours, not positions in the price file ----------------------------------------------------
def test_a_missing_price_hour_does_not_shift_the_later_hours(base, tmp_path, monkeypatch):
    """Hours were once positions in the price file, so with hour 5's price rows gone every later hour took the next
    hour's inputs. Now hour 5 has no published price and hour 6 is still 5-6 AM EPT."""
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    root = _copy(base, tmp_path)
    _edit(root / "da_hrl_lmps.csv", lambda head, rows: [r for r in rows if _ept_hour(r, head) != (DAY_EPT, 4)])
    full, cut = PjmE2Source(PjmData(base)), PjmE2Source(PjmData(root))
    assert cut.hours(DAY) == full.hours(DAY) == list(range(1, 25))
    assert cut.hour(DAY, 6).interval_end == full.hour(DAY, 6).interval_end
    assert cut.hour(DAY, 6).published_lambda == full.hour(DAY, 6).published_lambda
    assert math.isnan(cut.hour(DAY, 5).published_lambda["PJM"])


# ---- E2 rows (interface v3) ---------------------------------------------------------------------------------------------------
def test_e2_rows_carry_what_they_lack_and_whether_they_priced_at_the_cap(base, tmp_path, monkeypatch):
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    model = PjmE2Model(PjmE2Source(PjmData(base)))
    rows = model.run_hours("inferred", DAY, model.hours(DAY))
    assert all(r["missing"] == "" and r["at_cap:PJM"] == 0.0 for r in rows)


# ---- a stored row's stamp covers the tables, the parsers and the day's files -------------------------------------------
def test_the_stamp_covers_every_parameter_table_and_the_modules_e2_reaches(base):
    """The stamp once hashed five hand-listed PJM files: no parameter table, no parser, no
    ladder, no penalty rule. It is now the shared derivation: every PJM module E2 reaches by import and every CSV in
    `params/`."""
    model = PjmE2Model(PjmE2Source(PjmData(base)))
    names = set(model.engine_sources())
    params = {f"chatlmp_pjm/params/{p.name}" for p in (Path(pm.__file__).parent / "params").glob("*.csv")}
    assert params and params <= names, sorted(params - names)
    for mod in ("data/offers.py", "data/prices.py", "data/series.py", "data/reserves.py", "data/dataminer.py",
                "rules/penalties.py", "rules/fast_start.py", "backcast/ladder.py", "backcast/provider.py",
                "backcast/runs.py", "market.py", "tables.py"):
        assert f"chatlmp_pjm/{mod}" in names, mod


def test_a_corrected_parameter_table_retires_the_stored_rows(base, tmp_path, monkeypatch):
    """Where it shows: E2 rows stored, then one table corrected (its bytes change). The stored rows'
    stamp no longer matches, so they are not served as current: the next run re-clears them."""
    monkeypatch.setenv(RESULTS_ENV, str(tmp_path / "res"))
    data = PjmData(base)
    model = data.hour_model()
    h = Harness(model, ResultStore(data.results_root(), **dict(data.store_layout())))
    h.run({DAY: list(model.hours(DAY))}, "inferred")
    assert len(h.load("inferred", [DAY])) == 24
    before = model.stamp("inferred", DAY)
    caps = (Path(pm.__file__).parent / "params" / "caps.csv").resolve()
    real = Path.read_bytes

    def corrected(self):
        out = real(self)
        return out + b"\n" if Path(self).resolve() == caps else out

    monkeypatch.setattr(Path, "read_bytes", corrected)
    assert model.stamp("inferred", DAY) != before
    # the next process (a fresh harness: it hashes the engine once) serves none of them as current
    later = Harness(model, ResultStore(data.results_root(), **dict(data.store_layout())))
    assert len(later.load("inferred", [DAY])) == 0 and len(later.load("inferred", [DAY], current=False)) == 24
    assert later.todo({DAY: list(model.hours(DAY))}, "inferred") == {DAY: list(range(1, 25))}


def test_the_inputs_key_names_each_days_files_by_content(base, tmp_path):
    """The key was once the files' names, sizes and times, over every day: a corrected export of the
    same size saved with the same time kept the stored rows. It is now each day's files by content."""
    root = _copy(base, tmp_path)
    key = PjmE2Source(PjmData(root)).inputs_key(DAY)
    assert set(key["files"]) == {"energy_market_offers", "da_hrl_lmps", "hrl_dmd_bids", "da_marginal_value",
                                 "da_reserve_market_results"}
    f = root / "hrl_dmd_bids.csv"
    st = f.stat()
    body = f.read_bytes()
    assert b"980.5" in body
    f.write_bytes(body.replace(b"980.5", b"980.6", 1))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert f.stat().st_size == st.st_size and f.stat().st_mtime_ns == st.st_mtime_ns
    assert PjmE2Source(PjmData(root)).inputs_key(DAY) != key


# ---- E0: a cut day fails (interval_minutes) ---------------------------------------------------------------------------------
def test_a_day_cut_to_a_few_hours_fails_e0(base, tmp_path):
    """Each E0 source states its interval length (60 day ahead), so a day-ahead file holding
    6 of a day's 24 hours fails E0's coverage rather than passing on what is left of it."""
    root = _copy(base, tmp_path)
    _edit(root / "da_hrl_lmps.csv",
          lambda head, rows: [r for r in rows if _ept_hour(r, head)[0] != DAY_EPT or _ept_hour(r, head)[1] < 6])
    code, res = _cli(_env(root, tmp_path), "markets", "backcast", "--market", "pjm", "--rung", "E0", "--start",
                     DAY.isoformat(), "--days", "1")
    assert res["ok"] is False and any("coverage" in r for r in res["reasons"]), res["reasons"]
    assert runner.rung("E0", [DAY], data=PjmData(root)).ok is False


# ---- a day before the definition ------------------------------------------------------------------------------------------
def test_a_day_before_the_dispatch_pricing_split_asks_for_a_later_day(tmp_path):
    """Before 2021-09-01 `MARKET_ON` must not raise `ModelError`, which the registry would report as an internal error
    to report against the package. It is `NotDefinedOn`: the op answers `unavailable`,
    "ask for a day from 2021-09-01"."""
    code, res = _cli(sandbox_env(CHATLMP_PLUGINS=PLUGINS), "markets", "params", "--market", "pjm", "--at", "2021-01-04")
    assert code == 4 and res["error"]["code"] == "unavailable", res
    assert "2021-09-01" in res["error"]["message"] + res["error"].get("fix", "")
    assert "report it" not in res["error"]["message"]
