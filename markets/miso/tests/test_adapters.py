"""Every synthetic fixture parses, into the records and values its generator wrote, with canonical times and signs."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone

import miso_synth as S
import pytest
from conftest import COMMITTED, SYNTHETIC, fixture_files

from chatlmp_markets.timeline import check_series, Interval

from chatlmp_miso import data, files
from chatlmp_miso.data import records as R
from chatlmp_miso.data._meta import TERMS_CODE
from chatlmp_miso.market import PRICE_SOURCES
from chatlmp_miso.rules.decompose import DERIVED_MEC

FILES = [p.name for p in fixture_files()]
UTC = timezone.utc


def utc(*a) -> datetime:
    return datetime(*a, tzinfo=UTC)


def parse(name: str):
    return data.parse(SYNTHETIC / name)


def test_committed_fixtures_are_the_generators_output():
    committed = sorted(p.name for p in COMMITTED.iterdir() if p.is_file() and p.name != S.MARKER)
    assert committed == sorted(S.committed_files()), "regenerate: python tests/fixtures/miso_synth.py"
    assert not [n for n in committed if n.endswith(".zip")], "a zip is built at test time, never committed"
    assert set(FILES) == set(S.all_files())  # the committed files and those built at test time (conftest)
    for name, blob in S.committed_files().items():  # byte for byte: the .xlsx carry one pinned time (S.PINNED)
        assert (COMMITTED / name).read_bytes() == blob, name
    marker = (COMMITTED / S.MARKER).read_text()
    assert marker == S.MARKER_TEXT and "invented" in marker, "the folder's marker: every file in it is invented"


@pytest.mark.parametrize("name", FILES)
def test_every_fixture_parses(name):
    p = parse(name)
    assert p.info.product == files.product_of(name)
    assert p.info.terms_code == TERMS_CODE
    assert p.info.days
    assert len(p.records) > 0
    for r in p.records:
        t = getattr(r, "interval_end", None)
        if t is not None:
            assert t.tzinfo is not None and t.utcoffset() == timedelta(0)
            assert t.minute % 5 == 0 and t.second == 0


# ---- prices ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,source", [("20260308_da_expost_lmp.csv", "da_expost_lmp"),
                                         ("20260308_da_exante_lmp.csv", "da_exante_lmp"),
                                         ("20261101_rt_lmp_prelim.csv", "rt_lmp_prelim"),
                                         ("20261101_rt_lmp_final.csv", "rt_lmp_final")])
def test_hourly_lmp(name, source):
    p = parse(name)
    day = p.info.days[0]
    assert p.info.price_source == source
    assert p.info.version == (source.rsplit("_", 1)[1] if source.startswith("rt_") else None)
    assert len(p.records) == len(S.NODES) * 24
    for r in p.records:
        i = [n for n, _ in S.NODES].index(r.node)
        k = int((r.interval_end - utc(day.year, day.month, day.day, 5)).total_seconds() // 3600) - 1
        assert 0 <= k < 24 and r.seconds == 3600
        assert (r.lmp, r.mcc, r.mlc) == (S.lmp(day, i, k), S.mcc(i, k), S.mlc(i, k))
        assert r.mec == pytest.approx(S.mec(day, k), abs=1e-9)
        assert r.node_type == dict(S.NODES)[r.node]
    # HE 1 ends at 01:00 EST = 06:00 UTC even on the daylight-saving days
    assert min(r.interval_end for r in p.records) == utc(day.year, day.month, day.day, 6)
    assert max(r.interval_end for r in p.records) == utc(day.year, day.month, day.day, 5) + timedelta(days=1)
    frame = p.frame()
    price, energy, loss, cong = PRICE_SOURCES[source]
    assert {"interval_end", "location", price, energy, loss, cong} <= set(frame.columns)
    assert frame.attrs["terms_code"].startswith("miso-files:")
    rep = _e0(frame, source)
    assert rep.ok and rep.energy.groups == 24, rep.reasons


def _e0(frame, source):
    """The derived MEC is one value per interval: the shared E0 check on the adapter's frame."""
    from chatlmp_markets.backcast import E0Spec, check_e0

    from chatlmp_miso.market import MARKET

    return check_e0(MARKET, E0Spec(source=source, price=PRICE_SOURCES[source][0]), frame)


def test_five_minute_lmp_week_across_the_spring_day():
    """Read through the invented example mapping (the product has no Readers' Guide layout)."""
    p = parse("20260309_5MIN_LMP.zip")
    assert p.info.days == tuple(date(2026, 3, 2) + timedelta(days=k) for k in range(7))
    by_node = {}
    for r in p.records:
        by_node.setdefault(r.node, []).append(r)
    assert set(by_node) == {n for n, _ in S.NODES}
    for node, recs in by_node.items():
        ends = sorted(r.interval_end for r in recs)
        assert len(ends) == 7 * 288
        assert ends[0] == utc(2026, 3, 2, 5, 5) and ends[-1] == utc(2026, 3, 9, 5)
        assert not check_series([Interval(e, 300) for e in ends], "5min")
    rep = _e0(p.frame(), "rt_5min_expost_lmp")
    assert rep.ok and rep.energy.groups == 7 * 288, rep.reasons
    fi, df = data.lmp.five_minute_frame((SYNTHETIC / "20260309_5MIN_LMP.zip").read_bytes(), "20260309_5MIN_LMP.zip")
    assert list(df.columns) == ["interval_end", "location", "LMP", "MCC", "MLC", DERIVED_MEC]
    assert len(df) == len(p.records)


# ---- reserves ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["20260308_asm_exante_damcp.csv", "20260308_asm_expost_damcp.csv",
                                  "20261101_asm_rtmcp_prelim.csv", "20261101_asm_rtmcp_final.csv"])
def test_hourly_mcp(name):
    p = parse(name)
    locs = Counter(r.location for r in p.records)
    assert locs["MISO Wide"] == len(S.MCP_TYPES) * 24 and locs["SYN.ALPHA"] == 3 * 24  # the CPNode section
    wide = {(r.mcp_type, r.interval_end): r for r in p.records if r.location == "MISO Wide"}
    day = p.info.days[0]
    r = wide[("GENSPINMCP", utc(day.year, day.month, day.day, 5) + timedelta(hours=7))]
    assert (r.product, r.side, r.price, r.zone) == ("spin", "gen", S.mcp(3, 0, 7), None)
    assert {r.product for r in p.records} == {"reg", "spin", "supp"}
    node = next(r for r in p.records if r.location == "SYN.BRAVO_2")
    assert node.zone == S.ZONES[1]
    assert not p.notes


def test_unknown_mcp_type_is_kept_with_a_note():
    name, blob = S.asm_hourly("asm_rtmcp_final", S.FALL)
    blob = blob.replace(b"MISO Wide,-,SERREGMCP", b"MISO Wide,-,NEWTHINGMCP")
    p = data.parse(blob, name)
    odd = [r for r in p.records if r.mcp_type == "NEWTHINGMCP"]
    assert len(odd) == 24 and {r.product for r in odd} == {"other"}
    assert p.notes and "NEWTHINGMCP" in p.notes[0]


@pytest.mark.parametrize("name,day,zones", [("20261102_5min_exante_mcp.xlsx", S.FALL, len(S.ZONES)),
                                            ("20261109_5min_expost_mcp.xlsx", S.EXPOST_DAY, 2)])
def test_five_minute_mcp(name, day, zones):
    """Read through the invented example mapping (the product has no Readers' Guide layout)."""
    p = parse(name)
    assert list(p.info.days) == [day]
    ends = sorted({r.interval_end for r in p.records})
    assert len(ends) == 288
    assert ends[0] == utc(day.year, day.month, day.day, 5, 5)  # the mapping reads its stamps as the interval's beginning
    assert {r.product for r in p.records} == {"reg", "spin", "supp"}
    assert len({r.location for r in p.records}) == zones


@pytest.mark.parametrize("name,products", [("20260308_da_exante_str_mcp.xlsx", {"str"}),
                                           ("20261101_da_expost_ramp_mcp.xlsx", {"ramp_up", "ramp_down"})])
def test_zonal_hourly(name, products):
    """STR (product fixed by the mapping) and ramp (product mapped from a column), read through the example mapping."""
    p = parse(name)
    assert {r.product for r in p.records} == products
    assert {r.location for r in p.records} == set(S.ZONES)
    r = next(r for r in p.records if r.location == S.ZONES[2] and r.price and r.product != "ramp_down")
    day = p.info.days[0]
    he = int((r.interval_end - utc(day.year, day.month, day.day, 5)) / timedelta(hours=1))
    assert r.price == S.zonal_price(he, 3)


# ---- constraints -------------------------------------------------------------------------------------------------
def test_da_binding_constraints():
    p = parse("20260307_da_bc.xls")
    assert p.info.days == (date(2026, 3, 8),) and p.info.published == date(2026, 3, 7)
    assert all(r.seconds == 3600 for r in p.records)
    assert all(r.shadow_price < 0 < r.mu and r.mu == -r.shadow_price for r in p.records)
    first = min(p.records, key=lambda r: r.interval_end)
    assert first.interval_end == utc(2026, 3, 8, 6) and first.constraint_id == "100001"  # HE '01'
    res = [r for r in p.records if r.kind == "reserve"]
    assert res and all(r.description == "SYN reserve procurement SYN.RZ3" and r.curve == ((100.0, None),) for r in res)
    tx = [r for r in p.records if r.kind == "transmission"]
    assert tx and all(r.curve == ((100.0, 700.0), (102.0, 1000.0)) for r in tx)
    assert {r.nerc_id for r in p.records} == {None, "30001"}


@pytest.mark.parametrize("name,override", [("20261102_rt_bc.xls", False), ("20261102_rt_or.xls", True)])
def test_rt_binding_constraints(name, override):
    p = parse(name)
    assert p.info.days == (S.FALL,)
    assert all(r.seconds == 300 for r in p.records)
    ends = sorted(r.interval_end for r in p.records)
    assert ends[0] == utc(2026, 11, 1, 5, 5)  # 00:00 is the first interval's beginning
    assert ends[-1] <= utc(2026, 11, 2, 5)
    assert all(r.override is override for r in p.records)
    assert all((r.reason is not None) is override for r in p.records)


@pytest.mark.parametrize("name,seconds", [("2026_da_bc_HIST.csv", 3600), ("2026_rt_bc_HIST.csv", 300)])
def test_hist_binding_constraints(name, seconds):
    """Read through the invented example mapping (no Readers' Guide this package names shows the layout)."""
    p = parse(name)
    assert set(p.info.days) == {S.SPRING, S.FALL}
    assert all(r.seconds == seconds and r.mu > 0 for r in p.records)
    assert {r.kind for r in p.records} == {"transmission", "reserve"}
    assert {r.curve for r in p.records if r.kind == "transmission"} == {((100.0, 700.0),)}


def test_bcsf():
    p = parse("20260307_DA_bcsf.xls")
    by = {r.constraint_id: r for r in p.records}
    assert set(by) == {"100001", "100002", "100003"}
    xf = by["100002"]
    assert (xf.device_type, xf.from_station, xf.to_station, xf.from_kv, xf.to_kv) == ("XF", "SYNST1", "SYNST2",
                                                                                      345.0, 138.0)
    assert by["100003"].direction == -1


def test_power_balance_and_scheduled_flow():
    da = parse("20260307_da_pbc.csv")
    assert [r.interval_end for r in da.records] == [utc(2026, 3, 8, 5) + timedelta(hours=h) for h in (17, 18, 19)]
    assert all(r.kind == "power_balance" and r.seconds == 3600 and r.mu > 0 for r in da.records)
    assert da.records[0].curve == ((0.0, 500.0), (100.0, 1000.0))
    rt = parse("20261102_rt_pbc.csv")
    assert rt.records[0].interval_end == utc(2026, 11, 1, 19, 5) and rt.records[0].seconds == 300
    fl = parse("20261102_rt_irsf.csv")
    ends = [r.interval_end for r in fl.records]
    assert ends[0] == utc(2026, 11, 1, 5, 5) and ends[-1] == utc(2026, 11, 2, 5)  # stamps are interval ends
    assert len(ends) == 288 - len([k for k in range(1, 289) if k % 7 == 3])
    assert fl.info.days == (S.FALL,)  # the day the stamps fall in (the guide shows no title lines)


def test_scheduled_flow_holds_one_market_day():
    name, blob = S.irsf(date(2026, 11, 2))
    text = blob.decode().replace("11/01/2026 12:00,", "11/02/2026 12:00,", 1)
    with pytest.raises(data.FormatError, match="not in market day 2026-11-01"):
        data.parse(text.encode(), name)


def test_power_balance_reads_the_guide_column_table_spelling():
    """The SRPB guides' Figure 1 writes MARKET_HOUR_EST, ...; their column table writes Market Hour EST, ...: both."""
    name, blob = S.pbc("da", date(2026, 3, 7))
    spelled = blob.decode().replace(S.PBC_HEAD, "Market Hour EST,Constraint Name,Preliminary Shadow Price,Curve Type,"
                                                "BP1,PC1,BP2,PC2,BP3,PC3,BP4,PC4,Override,Reason")
    assert data.parse(spelled.encode(), name).records == data.parse(blob, name).records


def test_empty_power_balance_day():
    name, blob = S.pbc("da", date(2026, 3, 7), binding=False)
    p = data.parse(blob, name)
    assert p.records == () and p.info.days == (date(2026, 3, 8),)


# ---- load, generation, margin, interchange -----------------------------------------------------------------------
def test_zone_load():
    p = parse("20260309_df_al.xls")
    assert p.info.days == tuple(date(2026, 3, 8) + timedelta(days=k) for k in range(3))
    assert {r.zone for r in p.records} == set(S.LRZ)
    r = next(r for r in p.records if r.zone == "SYNZ4" and r.interval_end == utc(2026, 3, 8, 5 + 9))
    assert r.mtlf_mw == S.zone_load(3, 9, S.SPRING) and r.actual_mw == r.mtlf_mw - 37.5
    assert all(r.actual_mw is None for r in p.records if r.interval_end > utc(2026, 3, 9, 5))


def test_region_forecast_in_mw():
    """Read through the example mapping."""
    p = parse("20261031_sr_la_rg.csv")
    assert len(p.info.days) == 3 and {r.region for r in p.records} == set(S.REGIONS)
    r = next(r for r in p.records if r.region == "Central" and r.interval_end == utc(2026, 11, 1, 5 + 4))
    assert r.mtlf_mw == pytest.approx(S.region_mw(1, 4, 1)[0], abs=1e-6)
    assert r.outage_mw == pytest.approx(S.region_mw(1, 4, 1)[1], abs=1e-6)
    assert {r.published for r in p.records} == {date(2026, 10, 31)}  # no column mapped: the file name's day


def test_a_mapping_scales_a_column_in_another_unit(monkeypatch, tmp_path):
    """`scale` multiplies a mapped number field: here an invented file's kW into the field's MW."""
    name, blob = S.nai_json(S.SPRING)
    mapping = ('[nai]\ntime = { column = "EXAMPLE_INTERVAL_END", format = "%Y-%m-%d %H:%M", stamp_is = "end", '
               'minutes = 5 }\ncolumns = { EXAMPLE_MW = "posted" }\nfixed = { counterparty = "MISO" }\n'
               'records = "example_rows"\nnet_import_sign = 1\nscale = { posted = 0.001 }\n')
    monkeypatch.setenv("CHATLMP_MISO_MAPPING", str(_mapping(tmp_path, mapping)))
    r = data.parse(blob, name).records[0]
    assert r.posted == pytest.approx(-2.7) and r.net_import_mw == pytest.approx(-2.7)


def test_fuel_mix():
    p = parse("20261102_sr_gfm.xlsx")
    assert {r.market for r in p.records} == {"rt", "da"}
    assert {r.region for r in p.records} == {"Central", "North", "South"}
    assert {r.fuel for r in p.records} == set(S.FUELS)
    r = next(r for r in p.records if r.market == "da" and r.region == "North" and r.fuel == "Gas"
             and r.interval_end == utc(2026, 11, 1, 5 + 2))
    assert r.mw == S.fuel_mw(1, 1, 2)


def test_operating_margin():
    p = parse("20260306_mom.xlsx")
    assert all(isinstance(r, R.OperatingMargin) for r in p.records)
    assert {(m.section, m.item) for m in p.records} == set(S.MARGIN_LINES)
    assert len(p.records) == 3 * 3 * len(S.MARGIN_LINES)


def test_interchange_signs():
    nd = parse("20261031_sr_nd_is.xls")
    assert nd.info.days == (S.FALL,)
    assert {r.counterparty for r in nd.records} == set(S.COUNTERPARTIES)
    # the next-day guide, section 3.3: imports are positive
    assert all(r.net_import_mw == r.posted and r.sign == "guide" for r in nd.records)
    nsi = parse("20261101T1000_nsi_5min.json")  # the example mapping says its invented file writes imports positive
    assert all(r.net_import_mw == r.posted and r.sign == "mapping" for r in nsi.records)
    miso = [r for r in nsi.records if r.counterparty == "MISO"]
    assert len(miso) == 24 and miso[0].interval_end == utc(2026, 11, 1, 15, 5)
    nai = parse("20260308_nai.json")
    assert nai.records[0].interval_end == utc(2026, 3, 8, 9, 20) and nai.records[0].net_import_mw == -2700.0


# ---- the generic reader ----------------------------------------------------------------------------------------------
def test_a_mapped_product_without_a_mapping_is_refused_with_the_reason(monkeypatch, tmp_path):
    monkeypatch.setenv("CHATLMP_MISO_MAPPING", str(tmp_path / "none.toml"))
    with pytest.raises(data.FormatError, match="no column mapping for rt_5min_expost_lmp"):
        parse("20260309_5MIN_LMP.zip")
    assert parse("20260308_da_exante_lmp.csv").records  # a guide-documented product needs none


def test_the_example_mapping_is_invented():
    """Every column name the shipped example maps is an invented EXAMPLE_* name."""
    from chatlmp_miso.data import mapped

    tables = mapped.load_mappings(mapped.EXAMPLE)
    assert set(tables) == set(mapped.MAPPED)
    for product, t in tables.items():
        cols = [*t["columns"], *(v for k, v in t["time"].items() if k.endswith("_column") or k == "column")]
        assert cols and all(c.startswith("EXAMPLE_") for c in cols), (product, cols)
    assert "INVENTED" in mapped.EXAMPLE.read_text()


def _mapping(tmp_path, text: str):
    p = tmp_path / "mapping.toml"
    p.write_text(text)
    return p


def test_a_mapping_names_its_problem(monkeypatch, tmp_path):
    name, blob = S.nai_json(S.SPRING)
    base = ('[nai]\ntime = { column = "EXAMPLE_INTERVAL_END", format = "%Y-%m-%d %H:%M", stamp_is = "end", '
            'minutes = 5 }\ncolumns = { EXAMPLE_MW = "posted" }\nfixed = { counterparty = "MISO" }\n'
            'records = "example_rows"\n')
    for extra, why in (("", "net_import_sign"), ("net_import_sign = 1\nsurprise = 2\n", "unknown keys"),
                       ('net_import_sign = 1\n[nai.scale]\nwhat = 2.0\n', "not a field")):
        monkeypatch.setenv("CHATLMP_MISO_MAPPING", str(_mapping(tmp_path, base + extra)))
        with pytest.raises(data.FormatError, match=why):
            data.parse(blob, name)
    monkeypatch.setenv("CHATLMP_MISO_MAPPING", str(_mapping(tmp_path, "[not_a_product]\n")))
    with pytest.raises(data.FormatError, match="names no MISO product"):
        data.parse(blob, name)


def test_a_mapped_cell_that_does_not_convert_is_refused(monkeypatch):
    name, blob = S.nai_json(S.SPRING)
    bad = blob.replace(b'"-2700.00"', b'"n/a"', 1)
    with pytest.raises(data.FormatError, match="data row 1 EXAMPLE_MW: 'n/a' is not a number"):
        data.parse(bad, name)
    twice = S.nai_json(S.SPRING)[1].replace(b"04:25", b"04:20", 1)
    with pytest.raises(data.FormatError, match="the same record twice"):
        data.parse(twice, name)


def test_a_mapping_table_for_a_guide_product_is_refused(monkeypatch, tmp_path):
    """A product with a Readers' Guide layout is read in that layout only: a table for it names the problem."""
    import json

    rows = [{"EXAMPLE_DAY": "2026-03-08", "EXAMPLE_HOUR_ENDING": he, "EXAMPLE_NODE": "SYN.ALPHA",
             "EXAMPLE_PRICE": 20 + he, "EXAMPLE_CONGESTION": 1, "EXAMPLE_LOSS": 0.5} for he in range(1, 25)]
    monkeypatch.setenv("CHATLMP_MISO_MAPPING", str(_mapping(tmp_path, (
        '[da_exante_lmp]\ntime = { day_column = "EXAMPLE_DAY", hour_ending_column = "EXAMPLE_HOUR_ENDING" }\n'
        'columns = { EXAMPLE_NODE = "node", EXAMPLE_PRICE = "lmp", EXAMPLE_CONGESTION = "mcc", EXAMPLE_LOSS = "mlc" }\n'))))
    with pytest.raises(data.FormatError, match="has its own reader"):
        data.parse(json.dumps(rows).encode(), "20260308_da_exante_lmp.csv")
