"""Every synthetic fixture parses, in SPP's exact formats, into the records the back-cast and the node registry use;
every product the package reads (`chatlmp_spp.files`) has an adapter and a fixture; the file names give the right
product, day and version."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from chatlmp_markets.nodes.registry import NodeRegistry
from chatlmp_spp import data
from chatlmp_spp import files as F
from chatlmp_spp.data import lmp, names, offers, registry
from chatlmp_spp.tables import table

FIX = Path(__file__).resolve().parent / "fixtures" / "spp"
FILES = sorted(FIX.glob("*.csv"))  # every SPP file is a CSV; the folder also holds the engine's SYNTHETIC mark
UTC = timezone.utc


def parsed(name: str):
    return data.read(FIX / name)


REPEATED_HOUR = {"OPERATOR-INITIATED-COMMITMENTS-20261102.csv"}  # holds the fall-back day's 01:30 on purpose


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_fixture_parses_cleanly(path):
    """Every fixture parses with no issue, but the one written to hold the fall-back day's repeated hour, whose only
    issues are that hour's `ambiguous_time`."""
    r = data.read(path)
    assert r.records, path.name
    if path.name in REPEATED_HOUR:
        assert r.issues and {i.kind for i in r.issues} == {"ambiguous_time"}, r.issues
    else:
        assert r.ok, [(i.kind, i.detail, i.line) for i in r.issues]
    for rec in r.records:
        for f in ("interval_end", "start", "time"):
            t = getattr(rec, f, None)
            if t is not None:
                assert t.tzinfo is not None and t.utcoffset() == timedelta(0)  # canonical: aware UTC


def test_every_product_has_an_adapter_and_a_fixture():
    scheduled = [f.key for f in F.FAMILIES]
    assert set(scheduled) <= set(data.ADAPTERS), set(scheduled) - set(data.ADAPTERS)
    assert set(F.HEADERS) == set(scheduled) and set(F.UNVERIFIED) <= set(scheduled)
    covered = {names.identify(p.name).product for p in FILES}
    assert set(scheduled) <= covered, set(scheduled) - covered


def test_fixture_names_match_the_file_name_patterns():
    """The fixtures carry SPP's exact names: each matches exactly one product's file-name pattern (the interval file is
    the one prelim version, matched by names only)."""
    for p in FILES:
        hits = [f.key for f in F.matching(p.name)]
        if p.name == "RTBM-LMP-SL-202611072210.csv":
            assert hits == []
            continue
        assert len(hits) == 1, (p.name, hits)


def test_fixture_values_are_invented():
    """No real settlement location, pnode or offer code: every name in the price files is a SYN placeholder."""
    for name in ("DA-LMP-SL-202611070100.csv", "RTBM-LMP-DAILY-SL-20261107.csv", "DA-LMP-B-202611070100.csv"):
        for r in parsed(name).records:
            assert r.location.startswith("SYN") and r.pnode.startswith("SYN")
    for r in parsed("DA-ENERGY-OFFERS-202608090100.csv").records:
        assert re.fullmatch(r"[01]_SYN\w+", r.rcode)


def test_names_identify_product_day_and_version():
    f = names.identify("DA-LMP-SL-202611070100.csv")
    assert (f.product, f.day, f.version, f.kind) == ("spp.da-lmp-sl", date(2026, 11, 7), "final", "day")
    f = names.identify("RTBM-LMP-SL-202611072210.csv")
    assert (f.product, f.version, f.kind, f.stamp) == ("spp.rtbm-lmp-sl", "prelim", "interval",
                                                      datetime(2026, 11, 7, 22, 10))
    assert names.identify("RTBM-LMP-SL-latestInterval.csv").version == "prelim"
    f = names.identify("DA-LMP-MONTHLY-SL-202604.csv")
    assert (f.version, f.kind, f.month) == ("final", "monthly", date(2026, 4, 1))
    f = names.identify("Flowgates.csv")
    assert (f.product, f.version, f.kind) == ("spp.flowgates", None, "snapshot")
    with pytest.raises(ValueError):
        names.identify("2024.zip")
    with pytest.raises(ValueError):
        names.identify("NOT-AN-SPP-FILE-20261107.csv")


def test_final_wins_over_prelim_whatever_the_order():
    pre = parsed("RTBM-LMP-SL-202611072210.csv")
    fin = parsed("RTBM-LMP-DAILY-SL-20261107.csv")
    end = datetime(2026, 11, 8, 4, 10, tzinfo=UTC)
    for order in ((pre, fin), (fin, pre)):
        merged = {lmp.key(r): r for r in names.merge(order, lmp.key)}
        r = merged[("SYN_EAST_B", end)]
        assert r.lmp != 99.0  # the prelim's price is replaced by the daily roll-up's
        assert len(merged) == len(fin.records)


def test_lmp_records_carry_areas_and_the_identity():
    r = parsed("DA-LMP-SL-202611070100.csv")
    assert {x.area for x in r.records} == {"SWPP", "SWPW"}
    first = min(r.records, key=lambda x: x.interval_end)
    assert first.interval_end == datetime(2026, 11, 7, 7, tzinfo=UTC)  # HE01 CST ends 07:00 UTC
    for x in r.records:
        assert abs(x.lmp - (x.mec + x.mlc + x.mcc)) < 1e-6


def test_area_codes_map_onto_the_tables_areas():
    """The BAA codes the adapters map (the published file format, a constant of the reader) land on the tables' area
    ids, one code per area."""
    from chatlmp_spp.data import _read

    ids = str(table().value("area.ids", date(2026, 11, 7))).split(";")
    assert sorted(_read.AREA_OF_CODE.values()) == sorted(ids) and len(set(_read.AREA_OF_CODE.values())) == len(ids)


def test_lmp_frame_passes_e0_against_the_market():
    """The adapter's frame is the one E0 reads: the market's identity and one energy price per area-interval."""
    from chatlmp_markets.backcast import E0Spec, check_e0
    from chatlmp_spp.market import current

    m = current()
    frame = lmp.frame(parsed("DA-LMP-SL-202611070100.csv").records)
    # Built here, not with e0_spec(m, ...): the skeleton's E0 rung lists its sources by name, while the harness
    # reads one config mapping per source (left to the E0 work package).
    spec = E0Spec(source="da_lmp_by_location", price="LMP", rounding=0.0001, area="area")
    rep = check_e0(m, spec, frame)
    assert rep.identity.ok, rep.reasons
    assert rep.energy.failures == 0 and rep.energy.groups == 48  # one MEC per area-hour, two areas
    assert float(rep.errors["error"].abs().max()) < 1e-9


def test_reserves_constraints_curves_and_clearing():
    mcp = parsed("DA-MCP-202611070100.csv").records
    # no BAA column in the DA file: a zone's area is unknown here (the registry file says it), a rollup row is its area
    assert {(r.zone, r.area, r.rollup) for r in mcp} == {("1", None, False), ("21", None, False), ("SPP", "SWPP", True),
                                                         ("SWPW", "SWPW", True)}
    assert set(dict(mcp[0].values)) == {"regup", "regdn", "spin", "supp", "ramp_up", "ramp_dn", "uncertainty"}
    rt = parsed("RTBM-MCP-DAILY-20261107.csv").records
    assert "regdn_mileage" in dict(rt[0].values)  # the " RegDNMile" header with its stray space
    bc = parsed("RTBM-DAILY-BC-20261107.csv").records
    assert bc[0].rt_effective_limit == 380.5 and bc[0].initial_effective_limit == 390.25
    el = parsed("RTBM-EFFLIMIT-20260330.csv").records
    assert el[0].rt_effective_limit == 190.0  # spelled "Realtime Effective Limit" there
    da_bc = parsed("DA-BC-202611070100.csv").records
    assert any(r.shadow_price == -1500.0 for r in da_bc) and da_bc[0].contingency == "1001"
    reg = parsed("SCARCITY-DEMAND-REGUP-20261107.csv").records
    assert len(reg[0].points) == 6 and reg[0].requirement_mw == 300.0 and reg[0].factors[0] == 0.3
    ramp = parsed("SCARCITY-DEMAND-RAMPUP-RAMPDN-20261107.csv").records
    assert {c.product for c in ramp} == {"ramp_up", "ramp_dn"} and all(len(c.points) == 2 for c in ramp)
    assert all(c.end - c.start == timedelta(hours=24) for c in ramp)
    mc = parsed("DA-MC-202611070100.csv").records
    assert mc[0].smp is not None and mc[0].get("cleared_virtual_bid") == 300.0


def test_offers_stay_masked():
    r = parsed("DA-ENERGY-OFFERS-202608090100.csv").records
    assert {x.side for x in r} == {"offer", "bid"}
    a = [x for x in r if x.rcode == "1_SYN0A1"][0]
    assert a.points == ((1.7, 12.46), (2.0, 12.47)) and a.sloped is False
    for f in offers.EnergyOffer.__dataclass_fields__:
        assert f not in ("location", "unit", "company", "area", "resource")
    orr = parsed("DA-OR-OFFERS-202608090100.csv").records
    assert orr[0].product == "" and orr[0].price is None  # empty product and price cells occur


def test_forecasts_skip_placeholders():
    mtlf = parsed("OP-MTLF-202611072200.csv")
    assert len(mtlf.records) == 6 and all(r.issued == datetime(2026, 11, 7, 22, 0) for r in mtlf.records)
    rf = parsed("RF_RESERVE_ZONE-202611072200.csv").records
    assert {(r.zone, r.area) for r in rf} == {("1", "SWPP"), ("21", "SWPW")}


def test_commitments_in_the_repeated_hour_are_named_ambiguous():
    """The file has no GMT column, and a location can be listed at one stamp more than once (several
    commitments), so row order cannot tell the fall-back day's two passes apart. Two rows at 01:30 were read as 06:30Z
    and 07:30Z with no issue (this test asserted that), three refused the file, and one was silently daylight time. Every
    row in the repeated hour is now kept, read on its first (daylight) pass, and named as an `ambiguous_time` issue that
    gives both instants; a time outside that hour reads as before."""
    p = parsed("OPERATOR-INITIATED-COMMITMENTS-20261102.csv")
    twice = [x.start for x in p.records if x.location == "SYNZ2"]
    assert twice == [datetime(2026, 11, 1, 6, 30, tzinfo=UTC)] * 2
    amb = p.issues_of("ambiguous_time")
    assert [i.key for i in amb] == ["SYNZ2", "SYNZ2"] and all("07:30" in i.detail and "06:30" in i.detail for i in amb)
    assert [x.start for x in p.records if x.location == "SYNZ1"] == [datetime(2026, 10, 19, 10, 0, tzinfo=UTC),
                                                                     datetime(2026, 10, 19, 10, 30, tzinfo=UTC)]
    head = '"Location","Size","Start Time","Commitment Reason",\n'
    three = head + '"OPPD","10.000","11/01/2026 01:30","A",\n' * 3
    got = data.parse(three, "spp.operator-commitments", name="three.csv")
    assert len(got.records) == 3 and len(got.issues_of("ambiguous_time")) == 3  # read and named, never refused
    one = data.parse(head + '"OPPD","10.000","11/01/2026 01:15","A",\n', "spp.operator-commitments", name="one.csv")
    assert one.issues_of("ambiguous_time") and not one.ok


def test_registry_rows_feed_the_node_registry():
    sl = parsed("SL_to_Pnode_to_Zone_with_Area.csv").records
    b = [x for x in sl if x.settlement_location == "SYN_EAST_B"]
    assert b[0].effective_from == date(2017, 1, 1) and b[0].effective_to == date(2026, 5, 31)
    assert b[1].effective_from == date(2026, 6, 1) and b[1].effective_to is None
    hubs = parsed("Hub_Definitions.csv").records + parsed("Interface_Definitions.csv").records
    nodes, aggs, mems = registry.to_registry(sl, hubs, as_of=date(2026, 11, 7))
    reg = NodeRegistry("spp", nodes, aggs, mems)
    assert reg.weights("SYNIFACE", date(2026, 11, 7)) == {"SYNPN_A": 0.25, "SYNPN_B": 0.75}
    assert reg.node("SYNPN_B", date(2026, 7, 1)) is not None
    with pytest.raises(KeyError):  # a snapshot is never backdated
        reg.weights("SYNHUB", date(2026, 11, 6))


def test_flowgates_ttc_and_ties():
    fg = parsed("Flowgates.csv").records
    assert len(fg) == 2 and dict((s, (n, e)) for s, n, e in fg[0].ratings)["Summer"] == (380.0, 430.0)
    ttc = parsed("TTC_Updates.csv").records
    assert ttc[0].ttc == 500.0 and ttc[0].section == "active"  # the title line above the header
    assert ttc[1].section == "upcoming" and ttc[1].effective_window and ttc[1].ttc == 480.0  # the file's second table
    dc = parsed("DA-DC-TIEFLOW-20261107.csv").records
    assert {r.tie for r in dc} == {"MILES_CITY", "STEGALL"}
    assert min(r.interval_end for r in dc) == datetime(2026, 11, 7, 7, tzinfo=UTC)
    tf = parsed("TieFlows_Sep2025.csv").records
    assert {r.interface for r in tf} >= {"SPP_NSI", "SYN_TIE_X"}
