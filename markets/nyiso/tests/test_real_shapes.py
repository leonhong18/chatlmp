"""Regressions for what real NYISO files contradicted (read by `tests/test_real_files.py`), each written here in the
file's exact shape with invented names, values and stamps. No value or stamp comes from a NYISO file."""
from __future__ import annotations

import datetime as dt
import io
import zipfile
from pathlib import Path

import pandas as pd
import pytest
from chatlmp_markets.backcast import E0Spec, check_e0
from chatlmp_markets.data import unread
from conftest import ENV  # noqa: F401  (the sandbox is set before the core imports)

from chatlmp_nyiso import data, market as mk
from chatlmp_nyiso.backcast import e2 as E2
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.backcast import run as R
from chatlmp_nyiso.commands import nyiso as ops
from chatlmp_nyiso.data import constraints, flows, load, registry
from chatlmp_nyiso.data._base import AdapterError, Table, parse_name

DAY = dt.date(2026, 11, 5)
UTC = dt.timezone.utc


def utc(hour: int, minute: int, second: int = 0) -> dt.datetime:
    return dt.datetime(2026, 11, 5, hour + 5, minute, second, tzinfo=UTC)  # EST is UTC-5 on this day


# ---- interface flows and PAR flows: stamps follow RTD runs ----------------------------------------------------------
HEADER = "Timestamp,Interface Name,Point ID,Flow (MWH),Positive Limit (MWH),Negative Limit (MWH)"


def interface_file(rows: list[tuple[str, float]], names=("SYNTH EAST", "SCH - SYNTH - NY")) -> bytes:
    lines = [HEADER]
    for t, f in rows:
        lines += [f"11/05/2026 {t},{n},{9000 + i},{f + i:.2f},2800,-9999" for i, n in enumerate(names)]
    return ("\n".join(lines) + "\n").encode()


def grid(skip=()) -> list[tuple[str, float]]:
    return [(f"{h:02d}:{m:02d}", 100 + h + m / 60) for h in range(24) for m in range(0, 60, 5) if f"{h:02d}:{m:02d}" not in skip]


def test_a_repeated_interface_stamp_is_kept_as_an_issue_not_an_error():
    rows = grid(skip=("10:50",))  # a stamp repeated and another missing, as a real file can have (invented stamps)
    i = rows.index(("10:40", 100 + 10 + 40 / 60))
    rows[i + 1:i + 1] = [("10:40", 555.5)]
    t = data.parse("interface-flows", interface_file(rows), name="20261105ExternalLimitsFlows.csv")
    assert len(t) == 2 * 288
    assert {i.kind for i in t.issues} == {"repeated", "missing"}
    for kind in ("repeated", "missing"):  # the same from every interface: said once
        hit = [i for i in t.issues if i.kind == kind]
        assert len(hit) == 1 and hit[0].key.startswith("2 series")


def test_flows_latest_keeps_the_files_last_row_of_a_repeated_stamp():
    t = data.parse("interface-flows", interface_file([("00:00", 10.0), ("00:00", 20.0), ("00:05", 30.0)]),
                   name="20261105ExternalLimitsFlows.csv")
    east = [r for r in flows.latest(t.records) if r.interface == "SYNTH EAST"]
    assert [(r.interval_end, r.flow_mw) for r in east] == [(utc(0, 5), 20.0), (utc(0, 10), 30.0)]


def test_par_flows_off_grid_and_missing_stamps_are_issues_said_once():
    head = '"Timestamp","Point ID","Flow (MWH)"\n'
    stamps = [t for t, _ in grid(skip=("10:50", "13:25"))] + ["13:17", "13:19"]
    stamps.sort()
    body = "".join(f'"11/05/2026 {t}:00",{p},12.5\n' for t in stamps for p in (9101, 9102))
    t = data.parse("par-flows", (head + body).encode(), name="20261105ParFlows.csv")
    assert len(t) == 2 * 288
    assert sorted(i.kind for i in t.issues) == ["missing", "off_grid"]
    assert all(i.key.startswith("2 series") for i in t.issues)


class _Files:
    def __init__(self, table):
        self._t = table

    def table(self, product, day):
        return self._t


class _Data:
    def __init__(self, table):
        self.files = _Files(table)


def test_e2_net_interchange_does_not_add_a_repeated_snapshot():
    rows = [("00:00", 100.0), ("00:00", 500.0), ("00:05", 100.0)]
    t = data.parse("interface-flows", interface_file(rows, names=("SCH - SYNTH - NY",)), name="20261105ExternalLimitsFlows.csv")
    src = E2.NyisoE2Source.__new__(E2.NyisoE2Source)
    src.data = _Data(t)
    assert src._net_interchange(DAY) == ({1: -(500.0 + 100.0) / 2}, {})  # one value per stamp, the file's last


def test_the_proxy_op_counts_a_repeated_snapshot_once():
    rows = [("00:00", 100.0), ("00:00", 500.0), ("00:05", 100.0)]
    t = data.parse("interface-flows", interface_file(rows, names=("SCH - SYNTH - NY",)), name="20261105ExternalLimitsFlows.csv")
    acc: dict = {}
    ops._flow_rows(acc, t)
    assert acc["SCH - SYNTH - NY"]["intervals"] == 2


# ---- real-time constraints ------------------------------------------------------------------------------------------
CON_HEADER = "Time Stamp,Time Zone,Limiting Facility,Facility PTID,Contingency,Constraint Cost($)\n"
FAC = "SYNTHA   115 SYNTHB   115 2,1990001,SYNTH-CONT_115_1"


def test_a_repeated_real_time_constraint_stamp_keeps_both_rows_and_latest_is_the_last():
    body = (f"11/05/2026 10:35:00,EST,{FAC},-66.00\n11/05/2026 10:40:00,EST,{FAC},-71.50\n"
            f"11/05/2026 10:40:00,EST,{FAC},-66.25\n11/05/2026 13:17:00,EST,{FAC},-0.08\n")
    t = data.parse("rt-constraints", (CON_HEADER + body).encode(), name="20261105LimitingConstraints.csv")
    assert len(t) == 4 and [i.kind for i in t.issues] == ["repeated"]
    assert [r.posted_cost for r in constraints.latest(t.records)] == [-66.00, -66.25, -0.08]  # off-grid row kept


def test_the_providers_constraints_have_one_row_per_interval_and_constraint(tmp_path):
    body = f"11/05/2026 10:40:00,EST,{FAC},-71.50\n11/05/2026 10:40:00,EST,{FAC},-66.25\n"
    folder = tmp_path / "rt-constraints" / DAY.isoformat()
    folder.mkdir(parents=True)
    (folder / "20261105LimitingConstraints.csv").write_text(CON_HEADER + body)
    frame, found = unread(prov.NyisoData(tmp_path).constraints(DAY, price_source="realtime_gen"))
    assert frame.shadow_price.tolist() == [-66.25]  # the shared shadow matrix sums rows: both would give -137.75
    assert any("repeated" in x for x in found)


def test_a_dni_row_is_marked_and_may_post_a_positive_cost():
    body = ("11/05/2026 07:00,EST,SYNTH ACTIVE DNI,1990003,ACTIVE DNI,0.47\n"
            "11/05/2026 08:00,EST,SYNTHA 138 SYNTHB 138 1,1990002, BASE CASE,-0.08\n")
    t = data.parse("dam-constraints", (CON_HEADER + body).encode(), name="20261105DAMLimitingConstraints.csv")
    assert [(r.is_dni, r.posted_cost, r.contingency) for r in t.records] == [(True, 0.47, "ACTIVE DNI"), (False, -0.08, "BASE CASE")]


def test_e1_reads_only_internal_buses():
    proxy = next(l.id for l in mk.MARKET.locations if l.kind == "proxy")
    ro = pd.DataFrame({"location": [proxy, "SYNTH_BUS"], "spread": [0.5, 0.0]})
    assert R._internal(ro, mk.MARKET).location.tolist() == ["SYNTH_BUS"]


# ---- the name lists -------------------------------------------------------------------------------------------------
GEN_HEADER = '"Generator Name","Generator PTID","Aggregation PTID","Subzone","Zone","Latitude","Longitude","Active"\n'


def test_a_generator_ptid_held_by_two_named_resources_is_an_issue_and_one_node():
    body = ('"SYNTH_DER_1",1355001,1800001,"SUB","NORTH",,,N\n"SYNTH_DER_2",1355001,1800002,"SUB","NORTH",,,N\n'
            '"SYNTH_UNIT",1355002,,"SUB","NORTH",44.1,-75.1,Y\n')
    t = data.parse("generators", (GEN_HEADER + body).encode(), name="generator.csv")
    assert len(t) == 3 and [i.kind for i in t.issues] == ["repeated_ptid"]
    rows = registry.node_rows(t.records, DAY, "generator.csv")
    assert sorted(r["id"] for r in rows) == ["1355001", "1355002"]


def test_a_repeated_generator_name_is_still_an_error():
    body = '"SYNTH_DER_1",1355001,1800001,"SUB","NORTH",,,N\n"SYNTH_DER_1",1355002,1800002,"SUB","NORTH",,,N\n'
    with pytest.raises(AdapterError, match="listed twice"):
        data.parse("generators", (GEN_HEADER + body).encode(), name="generator.csv")


def test_a_ptid_that_is_both_generator_and_transmission_node_gives_one_node():
    gens = data.parse("generators", (GEN_HEADER + '"SYNTH_UNIT",1355002,,"SUB","NORTH",44.1,-75.1,Y\n').encode(), name="generator.csv")
    nodes = data.parse("transmission-nodes", b'"Node Name","PTID","Subzone","Zone"\n"SYNTH_NODE","1355002","SUB","NORTH"\n',
                       name="activetransmissionnodes.csv")
    rows = registry.node_rows([*gens.records, *nodes.records], DAY, "x")
    assert [(r["id"], r["kind"]) for r in rows] == [("1355002", "gen")]


# ---- the load forecast's horizon -------------------------------------------------------------------------------------
COLS = '"Time Stamp","Capitl","Centrl","Dunwod","Genese","Hud Vl","Longil","Mhk Vl","Millwd","N.Y.C.","North","West","NYISO"\n'


def isolf_file(days: int) -> bytes:
    rows = [COLS]
    for d in range(days):
        day = DAY + dt.timedelta(days=d)
        rows += [f'"{day:%m/%d/%Y} {h:02d}:00",' + ",".join(["100"] * 11) + ",1100\n" for h in range(24)]
    return "".join(rows).encode()


@pytest.mark.parametrize("days", load.ISOLF_HORIZON_DAYS)
def test_a_six_or_seven_day_load_forecast_is_clean(days):
    assert data.parse("isolf", isolf_file(days), name="20261105isolf.csv").ok


def test_a_shorter_load_forecast_is_an_issue():
    assert [i.kind for i in data.parse("isolf", isolf_file(5), name="20261105isolf.csv").issues] == ["horizon"]


# ---- a bid zip saved under another name -----------------------------------------------------------------------------
def test_a_renamed_bid_zip_takes_its_month_from_its_member():
    fixture = Path(__file__).parent / "fixtures" / "nyiso" / "20260701biddata_ucdata_csv.zip"
    with zipfile.ZipFile(fixture) as z:
        member = z.namelist()[0]
        payload = z.read(member)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("20260701biddata_ucdata.csv", payload)
    t = data.parse("bids-uc", out.getvalue(), name="202607_ucdata.zip")
    assert t.file is not None and t.file.day == dt.date(2026, 7, 1)
    assert parse_name("20260701biddata_ucdata.csv").dataset == "biddata_ucdata"


# ---- transaction bids: real-time rows are quarter hours --------------------------------------------------------------
def tran_bids(rows: list[tuple[str, str, str, str]]) -> bytes:
    """A transaction bid file in the posted shape: (market, Date Time hour, Curve Start Time, Curve End Time) per
    row, invented masked IDs and curves."""
    from fixtures.make_fixtures import TRAN_HDR, pad

    out = [TRAN_HDR]
    for market, hour, start, end in rows:
        out.append(",".join([f" {hour}", pad("66666680", 32), pad("77777780", 32), f" {market}", ' "NYIS"',
                             ' "SYNTHPSE"', ' "88888870"', " ", " PJM", ' "7"', ' ""', " ", pad("25.00", 12), " ", " ",
                             pad("99999950", 32), "  3", f" {start}", f" {end}", pad("25.00", 12), pad("42.10", 12),
                             *([" ", " "] * 11), "  1"]))
    return ("\n".join(out) + "\n").encode()


def test_real_time_transaction_bids_are_stamped_by_their_quarter_hour():
    """Every transaction row was stamped Date Time + 1 h, 3,600 s; a posted file's real-time (HAM) rows
    are quarter hours (`Curve Start Time` 04:15:00 to `Curve End Time` 04:29:59), several sharing one Date Time, so
    summing MW by hour counted each 15-minute bid as an hour. The curve window now sets the interval; a day-ahead row
    with no window, or with the whole hour, is the hour."""
    h = "01JUL2026:04:00:00"
    t = data.parse("bids-transaction", tran_bids([
        ("HAM", h, "01JUL2026:04:00:00", "01JUL2026:04:14:59"), ("HAM", h, "01JUL2026:04:15:00", "01JUL2026:04:29:59"),
        ("HAM", h, "01JUL2026:04:30:00", "01JUL2026:04:44:59"), ("HAM", h, "01JUL2026:04:45:00", "01JUL2026:04:59:59"),
        ("DAM", h, "", ""), ("DAM", h, "01JUL2026:04:00:00", "01JUL2026:04:59:59")]),
        name="20260701biddata_tranbids.csv")
    ham = [r for r in t.records if r.market == "HAM"]
    assert [(r.interval_end.minute, r.seconds) for r in ham] == [(15, 900), (30, 900), (45, 900), (0, 900)]
    assert ham[-1].interval_end == dt.datetime(2026, 7, 1, 5, tzinfo=UTC)
    dam = [r for r in t.records if r.market == "DAM"]
    assert [(r.interval_end, r.seconds) for r in dam] == [(dt.datetime(2026, 7, 1, 5, tzinfo=UTC), 3600)] * 2


@pytest.mark.parametrize("start,end", [("01JUL2026:05:00:00", "01JUL2026:05:14:59"),
                                       ("01JUL2026:04:15:00", ""), ("01JUL2026:04:30:00", "01JUL2026:04:14:59")])
def test_a_curve_window_outside_its_hour_or_half_given_is_refused(start, end):
    with pytest.raises(AdapterError, match="tranbids"):
        data.parse("bids-transaction", tran_bids([("HAM", "01JUL2026:04:00:00", start, end)]),
                   name="20260701biddata_tranbids.csv")


# ---- E0 on a residual of exactly one posted cent ---------------------------------------------------------------------
def test_an_identity_residual_of_one_cent_passes_despite_floating_point():
    lbmp, ref, loss = 32.84, 31.50, 1.33  # 32.84 - 31.50 - 1.33 > 0.01 in floats (invented values), as real rows can be
    assert lbmp - ref - loss > 0.01
    t = dt.datetime(2026, 11, 5, 6, 0, tzinfo=UTC)
    cols = {"interval_end": [t, t], "location": ["SYNTH_BUS", "NYISO_LBMP_REFERENCE"], "seconds": [3600, 3600],
            "LBMP ($/MWHr)": [lbmp, ref], "Marginal Cost Losses ($/MWHr)": [loss, 0.0],
            "Marginal Cost Congestion ($/MWHr)": [0.0, 0.0], "Reference Bus LBMP ($/MWHr)": [ref, ref], "area": ["NYCA", "NYCA"]}
    cfg = next(s for s in R.rung_config("E0")["sources"] if s["source"] == "damlbmp_gen")
    rep = check_e0(mk.MARKET, E0Spec.from_config(cfg), pd.DataFrame(cols))
    assert rep.ok, rep.reasons


# ---- the time-weighted check reads generator buses too -----------------------------------------------------------------
def test_time_weighted_covers_the_generator_files():
    class Rec:
        def __init__(self, name, end, seconds, lbmp):
            self.name, self.interval_end, self.seconds, self.lbmp = name, end, seconds, lbmp
            self.advisory = False  # a PriceRecord's field: RTC advisory rows are left out of the recompute

    def table(*recs):
        return Table("x", None, recs)

    class Files:
        def table(self, product, day):
            if product == "rt-lbmp-gen":
                ends = [utc(0, 5), utc(0, 8), utc(1, 0)]
                return table(Rec("BUS", ends[0], 300, 30.0), Rec("BUS", ends[1], 180, 60.0), Rec("BUS", ends[2], 3120, 30.0))
            if product == "rt-tw-lbmp-gen":
                return table(Rec("BUS", utc(1, 0), 3600, 31.5))
            return None

    class Data:
        files = Files()

    class Clf:
        @staticmethod
        def classify(t):
            return "normal"

    out = R._time_weighted(Data(), [DAY], Clf())
    assert len(out) == 1 and set(out[0].metric) == {"time_weighted:generators"}
    assert out[0].error.abs().max() == pytest.approx(0.0, abs=1e-9)
