"""`chatlmp_ieso.fleet` and `chatlmp_ieso.load` on invented reports (`tests/fixtures/invented-reports`, marked
`SYNTHETIC`, written by its `make_invented.py`): the readers, the EST hour-ending time base across both daylight-saving
changes, the placement rule and the G1 and L1 arithmetic. Every name and number is invented; nothing touches the
network."""
from __future__ import annotations

import math
import runpy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from chatlmp_ieso import fleet, load

HERE = Path(__file__).resolve().parent / "fixtures" / "invented-reports"
GEN = HERE / "PUB_GenOutputCapability_20260308.xml"
UTC = timezone.utc


MAKER = SimpleNamespace(**runpy.run_path(str(HERE / "make_invented.py")))  # no bytecode left in the fixture folder


def utc(*a) -> pd.Timestamp:
    return pd.Timestamp(datetime(*a, tzinfo=UTC))


# --- the fixtures ---------------------------------------------------------------------------------------------------

def test_fixtures_are_the_generators_output_and_marked_invented():
    want = MAKER.files()
    on_disk = {p.name for p in HERE.iterdir() if p.is_file()}
    assert on_disk == set(want) | {"make_invented.py"}, "a file in the folder that the generator does not write"
    for name, text in want.items():
        assert (HERE / name).read_text(encoding="utf-8") == text, f"{name} differs from make_invented.py's output"
    assert (HERE / "SYNTHETIC").read_text().splitlines()[0].startswith("Invented files:")


# --- demand readers and the time base ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def demand():
    return load.read_demand(HERE / "PUB_Demand.csv")


@pytest.fixture(scope="module")
def zonal():
    return load.read_demand_zonal(HERE / "PUB_DemandZonal.csv")


def test_demand_reader_skips_the_backslash_lines_and_reads_every_hour(demand):
    assert list(demand.columns) == ["interval_end", "date", "hour", "market_demand_mw", "ontario_demand_mw"]
    assert len(demand) == 6 * 24
    first = demand.iloc[0]
    assert first["date"] == date(2026, 3, 7) and first["hour"] == 1
    assert first["ontario_demand_mw"] == MAKER.ontario(date(2026, 3, 7), 1)
    assert first["market_demand_mw"] == MAKER.ontario(date(2026, 3, 7), 1) + 1810
    assert str(demand["interval_end"].dt.tz) == "UTC"


@pytest.mark.parametrize("day", [date(2026, 3, 8), date(2026, 11, 1)])
def test_dst_days_have_24_est_hours_ending_on_the_hour(demand, day):
    rows = demand[demand["date"] == day]
    assert list(rows["hour"]) == list(range(1, 25))
    # HE h of day D ends at D 00:00 EST + h hours = D 05:00 UTC + h hours, on the DST days too
    assert list(rows["interval_end"]) == [utc(day.year, day.month, day.day, 5) + pd.Timedelta(hours=h)
                                          for h in range(1, 25)]


@pytest.mark.parametrize("first", [date(2026, 3, 7), date(2026, 10, 31)])
def test_three_days_across_a_dst_change_are_72_hours_with_no_gap_or_repeat(demand, first):
    run = demand[(demand["date"] >= first) & (demand["date"] < first + timedelta(days=3))]
    steps = run["interval_end"].diff().dropna().unique()
    assert len(run) == 72 and list(steps) == [pd.Timedelta(hours=1)]


def test_hour_end_and_day_hour_are_inverses_and_refuse_hours_outside_1_to_24():
    for day in (date(2026, 3, 8), date(2026, 11, 1), date(2026, 12, 31)):
        for h in range(1, 25):
            assert load.day_hour(load.hour_end(day, h)) == (day, h)
    assert load.hour_end(date(2026, 7, 1), 24) == datetime(2026, 7, 2, 5, tzinfo=UTC)
    for bad in (0, 25, True, 1.5):
        with pytest.raises(ValueError, match="1..24"):
            load.hour_end(date(2026, 1, 1), bad)
    with pytest.raises(ValueError, match="time zone"):
        load.day_hour(datetime(2026, 1, 1, 6))


def _csv(tmp_path, name, rows, header="Date,Hour,Market Demand,Ontario Demand"):
    p = tmp_path / name
    p.write_text("\\\\Hourly Demand Report,,,\n\\\\Created at 2000-01-01 00:00:00,,,\n" + header + "\n"
                 + "\n".join(rows) + "\n")
    return p


def test_demand_reader_refusals_and_missing_cells(tmp_path):
    with pytest.raises(load.DemandFileError, match="1..24"):
        load.read_demand(_csv(tmp_path, "a.csv", ["2026-01-01,25,100,90"]))
    with pytest.raises(load.DemandFileError, match="repeated"):
        load.read_demand(_csv(tmp_path, "b.csv", ["2026-01-01,1,100,90", "2026-01-01,1,101,91"]))
    with pytest.raises(load.DemandFileError, match="Ontario Demand"):
        load.read_demand(_csv(tmp_path, "c.csv", ["2026-01-01,1,100"], header="Date,Hour,Market Demand"))
    with pytest.raises(load.DemandFileError, match="YYYY-MM-DD"):
        load.read_demand(_csv(tmp_path, "d.csv", ["01/01/2026,1,100,90"]))
    with pytest.raises(load.DemandFileError, match="not a number"):
        load.read_demand(_csv(tmp_path, "e.csv", ["2026-01-01,1,x,90"]))
    frame = load.read_demand(_csv(tmp_path, "f.csv", ["2026-01-01,1,,90"]))
    assert math.isnan(frame.loc[0, "market_demand_mw"]) and frame.loc[0, "ontario_demand_mw"] == 90


def test_several_files_later_wins_and_demand_files_orders_them(tmp_path):
    old = _csv(tmp_path, "PUB_Demand_2026.csv", ["2026-01-01,1,100,90", "2026-01-01,2,100,91"])
    new = _csv(tmp_path, "PUB_Demand.csv", ["2026-01-01,2,200,191"])
    frame = load.read_demand([old, new])
    assert list(frame["ontario_demand_mw"]) == [90, 191]
    assert list(load.read_demand([new, old])["ontario_demand_mw"]) == [90, 91]
    (tmp_path / "PUB_DemandZonal.csv").write_text("x")
    (tmp_path / "PUB_Demand_2025.csv").write_text("x")
    (tmp_path / "PUB_Demand_notes.csv").write_text("x")
    demand, zonal = load.demand_files(tmp_path)
    assert [p.name for p in demand] == ["PUB_Demand_2025.csv", "PUB_Demand_2026.csv", "PUB_Demand.csv"]
    assert [p.name for p in zonal] == ["PUB_DemandZonal.csv"]
    assert load.demand_files(tmp_path / "absent") == ([], [])


def test_the_year_files_join_without_a_gap():
    demand, _ = load.demand_files(HERE)
    frame = load.read_demand(demand)
    last_2025 = frame[frame["date"] == date(2025, 12, 31)].iloc[-1]
    assert last_2025["hour"] == 24 and last_2025["interval_end"] == utc(2026, 1, 1, 5)


def test_zonal_reader_reads_the_ten_zones_total_and_diff(zonal):
    assert list(zonal.columns) == ["interval_end", "date", "hour", "ontario_demand_mw", *load.ZONES,
                                   "zone_total_mw", "diff_mw"]
    assert len(zonal) == 6 * 24
    assert (zonal[list(load.ZONES)].sum(axis=1) == zonal["zone_total_mw"]).all()
    assert (zonal["zone_total_mw"] - zonal["ontario_demand_mw"] == zonal["diff_mw"]).all()


def test_hour_demand_by_day_hour_or_interval_end(demand, zonal):
    a = load.hour_demand(demand, zonal, day=date(2026, 11, 1), hour=2)
    b = load.hour_demand(demand, zonal, interval_end=datetime(2026, 11, 1, 7, tzinfo=UTC))
    assert a == b
    assert a.ontario_demand_mw == MAKER.ontario(date(2026, 11, 1), 2) and a.issues == ()
    assert set(a.zones) == set(load.ZONES) and sum(a.zones.values()) == a.zone_total_mw
    assert a.as_dict()["interval_end"] == "2026-11-01T07:00:00+00:00"
    only_demand = load.hour_demand(demand, None, day=date(2026, 11, 1), hour=2)
    assert only_demand.zones is None and only_demand.market_demand_mw == a.market_demand_mw
    only_zonal = load.hour_demand(None, zonal, day=date(2026, 11, 1), hour=2)
    assert only_zonal.ontario_demand_mw == a.ontario_demand_mw and only_zonal.market_demand_mw is None
    with pytest.raises(LookupError, match="2026-06-01"):
        load.hour_demand(demand, zonal, day=date(2026, 6, 1), hour=5)
    with pytest.raises(ValueError):
        load.hour_demand(demand, day=date(2026, 11, 1))


def test_hour_demand_notes_when_the_two_reports_disagree(demand, zonal):
    z = zonal.copy()
    z.loc[0, "ontario_demand_mw"] += 40
    h = load.hour_demand(demand, z, day=date(2026, 3, 7), hour=1)
    assert h.ontario_demand_mw == demand.loc[0, "ontario_demand_mw"]
    assert len(h.issues) == 1 and "differs" in h.issues[0]


# --- L1 -------------------------------------------------------------------------------------------------------------

def _hour(ontario=1000.0, zones=None, market=None):
    total = None if zones is None else float(sum(zones.values()))
    return load.HourDemand(interval_end=datetime(2026, 3, 8, 6, tzinfo=UTC), day=date(2026, 3, 8), hour=1,
                           ontario_demand_mw=ontario, market_demand_mw=market, zones=zones, zone_total_mw=total,
                           diff_mw=None if total is None else total - ontario)


ZONE_MW = {z: 100.0 + 10 * i for i, z in enumerate(load.ZONES)}  # invented, sums to 1450


def test_l1_proportional_keeps_the_case_shares_and_balances():
    w = pd.Series({"b1": 10.0, "b2": 30.0, "b3": 0.0, "b4": -5.0, "b5": 1e-12, "b6": -1e-9})
    r = load.l1(w, _hour(1000.0, ZONE_MW))
    assert r.method == "proportional" and not r.zones_used and "no IESO zone label" in r.zone_reason
    assert r.bus_load_mw.to_dict() == {"b1": 250.0, "b2": 750.0, "b3": 0.0, "b4": 0.0, "b5": 0.0, "b6": 0.0}
    assert r.target_mw == 1000.0 and abs(r.balance_mw) < 1e-9 and r.passes
    assert [n.split(" (")[0] for n in r.notes] == ["2 bus load(s) within 1e-06 MW of zero", "1 negative bus load(s)"]
    d = r.as_dict()
    assert d["buses"] == 6 and d["buses_with_load"] == 2 and d["method"] == "proportional"


def test_l1_uniform_when_the_case_has_no_load():
    r = load.l1(np.zeros(4), _hour(1000.0))
    assert r.method == "uniform" and list(r.bus_load_mw) == [250.0] * 4 and r.passes


def test_l1_zonal_gives_each_zone_its_share_of_ontario_demand():
    buses = {f"{z}-{k}": z for z in load.ZONES for k in (1, 2)}
    w = pd.Series({b: (1.0 if b.endswith("-1") else 3.0) for b in buses})
    w["Toronto-1"] = w["Toronto-2"] = 0.0  # a zone whose buses carry no load is split equally
    r = load.l1(w, _hour(1400.0, ZONE_MW), pd.Series(buses))
    assert r.method == "zonal" and r.zones_used and r.zone_reason is None
    assert abs(r.allocated_mw - 1400.0) < 1e-9 and r.passes
    z = r.zones.set_index("zone")
    for name, mw in ZONE_MW.items():
        assert z.loc[name, "target_mw"] == pytest.approx(1400.0 * mw / 1450.0)
        assert z.loc[name, "allocated_mw"] == pytest.approx(z.loc[name, "target_mw"])
    assert r.bus_load_mw["Ottawa-2"] == pytest.approx(3 * r.bus_load_mw["Ottawa-1"])
    assert r.bus_load_mw["Toronto-1"] == pytest.approx(r.bus_load_mw["Toronto-2"])
    assert any("Zone Total" in n for n in r.notes)


@pytest.mark.parametrize("change, reason", [
    (lambda zone, w: zone.__setitem__("East-1", None), "no zone label"),
    (lambda zone, w: zone.__setitem__("East-1", "Atlantis"), "not IESO zones"),
    (lambda zone, w: zone.replace("Bruce", "Essa", inplace=True), "have demand but no bus"),
])
def test_l1_falls_back_to_proportional_and_says_why(change, reason):
    zone = pd.Series({f"{z}-1": z for z in load.ZONES})
    w = pd.Series(1.0, index=zone.index)
    change(zone, w)
    r = load.l1(w, _hour(1000.0, ZONE_MW), zone)
    assert r.method == "proportional" and not r.zones_used and reason in r.zone_reason
    assert abs(r.balance_mw) < 1e-9


def test_l1_without_a_zonal_row_and_with_market_demand():
    zone = pd.Series({f"{z}-1": z for z in load.ZONES})
    r = load.l1(pd.Series(1.0, index=zone.index), _hour(1000.0, None, market=1200.0), zone, demand="market")
    assert "no zonal demand row" in r.zone_reason and r.target_mw == 1200.0 and r.allocated_mw == pytest.approx(1200)
    assert any("exports" in n for n in r.notes)
    with pytest.raises(ValueError, match="demand must be"):
        load.l1([1.0], _hour(), demand="peak")
    with pytest.raises(LookupError):
        load.l1([1.0], _hour(market=None), demand="market")
    with pytest.raises(ValueError, match="no buses"):
        load.l1([], _hour())


# --- the generator report -------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def report():
    return fleet.read_gen_output_capability(GEN)


def test_gen_reader_reads_every_unit_and_hour(report):
    assert report.day == date(2026, 3, 8) and report.hours == tuple(range(1, 25)) and not report.partial
    u = report.units.set_index("name")
    assert len(u) == len(MAKER.UNITS) and u.loc["QUILLMERE-G1", "fuel"] == "GAS"
    assert u.loc["WRENFIELD BESS", "family"] == "other"
    h = report.hourly
    assert len(h) == len(MAKER.UNITS) * 24
    first = h[(h["name"] == "QUILLMERE-G1")]
    assert first["interval_end"].iloc[0] == utc(2026, 3, 8, 6) and first["interval_end"].iloc[-1] == utc(2026, 3, 9, 5)


def test_a_missing_energy_figure_is_missing_not_zero(report):
    h = report.hourly.set_index(["name", "hour"])
    assert math.isnan(h.loc[("FERNHOLLOW", 7), "output_mw"])
    assert h.loc[("FERNHOLLOW", 7), "capability_mw"] == 120


def test_nameplate_proxy_is_the_days_largest_available_capacity(report):
    u = report.units.set_index("name")
    assert u.loc["QUILLMERE-G1", "nameplate_mw"] == 300 == u.loc["QUILLMERE-G1", "max_capability_mw"]
    # wind and solar: capability is the forecast; the available capacity is the proxy
    assert u.loc["TALLPINEWF", "max_capability_mw"] < 99 == u.loc["TALLPINEWF", "nameplate_mw"]
    assert u.loc["MARSHGATE SF", "nameplate_mw"] == 50
    assert u.loc["ALDERBROOKA-G2", "nameplate_mw"] == 0  # out all day


def test_a_partial_version_holds_the_hours_so_far(tmp_path):
    p = tmp_path / "PUB_GenOutputCapability_20260308_v3.xml"
    p.write_text(MAKER.gen_xml(hours=range(1, 13)))
    rep = fleet.read_gen_output_capability(p)
    assert rep.partial and rep.hours == tuple(range(1, 13))
    assert fleet.gen_report_files(tmp_path) == {date(2026, 3, 8): p}
    (tmp_path / "PUB_GenOutputCapability_20260308_v12.xml").write_text("x")
    (tmp_path / "PUB_GenOutputCapability_20260308.xml").write_text("x")
    assert fleet.gen_report_files(tmp_path)[date(2026, 3, 8)].name == "PUB_GenOutputCapability_20260308_v12.xml"


@pytest.mark.parametrize("edit, match", [
    (lambda s: s.replace("IMODocument", "Document"), "not IMODocument"),
    (lambda s: s.replace("<Date>2026-03-08</Date>", "<Date>2026-03-09</Date>"), "not the day in its name"),
    (lambda s: s.replace("<GeneratorName>QUILLMERE-G2<", "<GeneratorName>QUILLMERE-G1<"), "repeated"),
    (lambda s: s.replace("<Hour>24</Hour>", "<Hour>25</Hour>", 1), "outside 1..24"),
    (lambda s: s.replace("<Hour>24</Hour>", "<Hour>23</Hour>", 1), "hour 23 repeated"),
    (lambda s: s.replace("<EnergyMW>0</EnergyMW>", "<EnergyMW>n/a</EnergyMW>", 1), "not a number"),
    (lambda s: s[:200], "not readable"),
])
def test_gen_reader_refusals(tmp_path, edit, match):
    p = tmp_path / GEN.name
    p.write_text(edit(GEN.read_text()))
    with pytest.raises(fleet.GenReportError, match=match):
        fleet.read_gen_output_capability(p)


# --- names and placement ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    ("ALDERBROOKA-G1", "ALDERBROOKA"),
    ("KESTRELPOINT-G1-G5", "KESTRELPOINT"),
    ("HAWTHORN HILLS-LT.G1", "HAWTHORNHILLS"),
    ("GLENRAVEN-LT.AG_T1", "GLENRAVEN"),
    ("ORLEN VASTMOOR-G11", "ORLENVASTMOOR"),
    ("BRAMBLE-T3", "BRAMBLE"),
    ("TALLPINEWF", "TALLPINE"),
    ("QUILLMERECGS", "QUILLMERE"),
    ("LINDENMOOR2 PGS", "LINDENMOOR"),
    ("MARSHGATE SF", "MARSHGATE"),
    ("WRENFIELD BESS", "WRENFIELD"),
    ("ABCGS", "ABCGS"),  # fewer than four letters would remain: the suffix stays
    ("Pine Hollow SS A 230", "PINEHOLLOW"),
    ("Fern Hollow Generating Station (tie) 115", "FERNHOLLOW"),
    ("Tallpine Wind Farm Substation 230", "TALLPINE"),
    ("St. Ambrose TS 115kV", "STAMBROSE"),
    ("OSM 99887766 230", None),
    ("Junction 77", None),
    ("Unmapped station 9", None),
    ("", None),
])
def test_name_key(name, key):
    k = fleet.name_key(name)
    assert (None if k is None else k.squash) == key


@pytest.mark.parametrize("a, b, score, rule", [
    ("PINEHOLLOW", "Pine Hollow TS", 1.0, "exact"),
    ("ORLEN VASTMOOR-G11", "Vastmoor TS 230", 0.9, "tokens"),
    ("ALDERBROOKA-G1", "Alderbrook SS A 500", 0.8, "prefix"),
    ("STRATHVLE", "Strathville TS", 0.7, "abbreviation"),
    ("NORTH LAKE", "Lake TS", 0.0, None),  # a shared place word alone is no match
    ("BRAMBLEDOWN", "Bramble TS", 0.0, None),  # the longer adds more than three letters
    ("ODDLY", "Tallpine TS", 0.0, None),
])
def test_name_score(a, b, score, rule):
    assert fleet.name_score(fleet.name_key(a), fleet.name_key(b)) == (score, rule)


# An invented network: (bus, bus name, fuel, Pmax)
NETWORK = [
    (10, "Alderbrook SS A 500", "nuclear", 1700.0),
    (11, "Quillmere Energy Centre 230", "gas", 600.0),
    (11, "Quillmere Energy Centre 230", "gas", 50.0),
    (12, "Fern Hollow Generating Station (tie) 115", "hydro", 130.0),
    (13, "Tallpine Wind Farm Substation 230", "wind", 100.0),
    (14, "Marshgate TS 230", "solar", 50.0),
    (15, "Cobbleford TS 115", "wind", 30.0),
    (16, "Strathville TS 115", "hydro", 55.0),
    (17, "Vastmoor TS 230", "gas", 410.0),
    (18, "OSM 99887766 230", "storage", 50.0),
    (19, "Lake TS 115", "wind", 40.0),
    (20, "Junction 77", "", 5.0),
    (21, "Wrenfield DS 115", "", 45.0),
]


def _network(rows=NETWORK):
    names = {b: n for b, n, _, _ in rows}
    return fleet.network_generators([r[0] for r in rows], [r[2] for r in rows], [r[3] for r in rows],
                                    bus_names=names, gen_ids=[f"g{r[0]}-{r[3]:g}" for r in rows])


EXPECTED = {  # unit -> (network gen, rule) or the reason's words
    "ALDERBROOKA-G1": ("g10-1700", "prefix"),
    "ALDERBROOKA-G2": ("g10-1700", "prefix"),
    "QUILLMERE-G1": ("g11-600", "exact"),
    "QUILLMERE-G2": ("g11-600", "exact"),
    "ORLEN VASTMOOR-G11": ("g17-410", "tokens"),
    "COBBLEFORD": "another fuel",
    "FERNHOLLOW": ("g12-130", "exact"),
    "STRATHVLE": ("g16-55", "abbreviation"),
    "TALLPINEWF": ("g13-100", "exact"),
    "NORTH LAKE": "no network generator's name matches",
    "MARSHGATE SF": ("g14-50", "exact"),
    "BIRCHWICK": "no network generator's name matches",
    "WRENFIELD BESS": ("g21-45", "exact"),  # a network generator with no fuel label is compatible
}


def test_placement_on_an_invented_network(report):
    p = fleet.place(report.units, _network()).set_index("name")
    for unit, want in EXPECTED.items():
        row = p.loc[unit]
        if isinstance(want, tuple):
            assert row["placed"] and (row["gen"], row["rule"]) == want, unit
            assert row["reason"] is None
        else:
            assert not row["placed"] and want in row["reason"], unit
    assert p.loc["COBBLEFORD", "best_label"] == "Cobbleford TS 115" and p.loc["COBBLEFORD", "best_fuel"] == "wind"
    assert p.loc["QUILLMERE-G1", "bus"] == 11 and p.loc["QUILLMERE-G1", "label"] == "Quillmere Energy Centre 230"


def test_placement_is_deterministic_whatever_the_order(report):
    a = fleet.place(report.units, _network())
    b = fleet.place(report.units.iloc[::-1].reset_index(drop=True), _network(NETWORK[::-1]))
    cols = ["name", "placed", "gen", "rule", "score"]
    pd.testing.assert_frame_equal(a[cols].sort_values("name").reset_index(drop=True),
                                  b[cols].sort_values("name").reset_index(drop=True))


def test_network_generators_takes_every_name_the_case_has():
    net = fleet.network_generators([1, 2], ["gas", "wind"], [10, 20], bus_names={1: "Bus One TS", 2: ""},
                                   gen_names=["Unit A", None], plant_names=["Plant A", "Plant B"])
    assert list(net["labels"]) == [("Unit A", "Plant A", "Bus One TS"), ("Plant B",)]
    with pytest.raises(ValueError, match="gen_fuel"):
        fleet.network_generators([1, 2], ["gas"], [10, 20])


# --- G1 -------------------------------------------------------------------------------------------------------------

def _placement(rows):
    return pd.DataFrame([{"name": n, "fuel": f, "nameplate_mw": mw, "placed": ok, "rule": "exact" if ok else None,
                          "reason": None if ok else "no network generator's name matches", "best_label": None,
                          "best_score": 0.0} for n, f, mw, ok in rows])


def test_g1_arithmetic_and_bars():
    p = _placement([
        ("N1", "NUCLEAR", 1000.0, True), ("N2", "NUCLEAR", 0.0, False),  # a zero-proxy unit adds no MW
        ("G1", "GAS", 900.0, True), ("G2", "GAS", 100.0, False),  # exactly the per-fuel bar
        ("W1", "WIND", 50.0, True), ("W2", "WIND", 30.0, False), ("W3", "WIND", 20.0, False),
    ])
    r = fleet.g1(p)
    o = r["overall"]
    assert (o["units_placed"], o["units_total"], o["mw_placed"], o["mw_total"]) == (3, 7, 1950.0, 2100.0)
    assert o["share_mw"] == round(1950 / 2100, 4) and o["passes"] is False and o["units_zero_proxy"] == 1
    assert r["by_fuel"]["NUCLEAR"]["share_mw"] == 1.0 and r["by_fuel"]["NUCLEAR"]["passes"]
    assert r["by_fuel"]["GAS"]["share_mw"] == 0.9 and r["by_fuel"]["GAS"]["passes"]
    assert r["by_fuel"]["WIND"]["share_mw"] == 0.5 and r["by_fuel"]["WIND"]["passes"] is False
    assert [u["name"] for u in r["unplaced_largest"]["WIND"]] == ["W2", "W3"]
    assert r["passes"] is False and r["placed_by_rule"] == {"exact": 3}


def test_g1_passes_only_when_every_bar_holds_and_says_what_it_could_not_measure():
    ok = fleet.g1(_placement([("A", "GAS", 960.0, True), ("B", "GAS", 40.0, False), ("C", "SOLAR", 0.0, False)]))
    assert ok["overall"]["share_mw"] == 0.96 and ok["passes"] is True
    assert ok["by_fuel"]["SOLAR"]["passes"] is None and "not_measured" in ok["by_fuel"]["SOLAR"]
    one_fuel_short = fleet.g1(_placement([("A", "GAS", 970.0, True), ("B", "WIND", 30.0, False)]))
    assert one_fuel_short["overall"]["passes"] and one_fuel_short["passes"] is False
    assert fleet.g1(_placement([]).reindex(columns=["name", "fuel", "nameplate_mw", "placed"]))["passes"] is None
