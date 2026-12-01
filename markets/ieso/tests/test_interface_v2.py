"""The IESO package on chatlmp-markets interface version 2: every workaround its migration note names is gone."""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from chatlmp_markets import Resolver, clock_on, dated_keys, parse_ref, references, registry, resolve
from chatlmp_markets.model.components import derive_columns

from chatlmp_ieso import market
from chatlmp_ieso.rules import interchange, reserves
from conftest import ROOT

DAY = date(2026, 11, 8)
SRC = ROOT / "src" / "chatlmp_ieso"
INTERTIES = ("XA.ALPHAPORT_XASI:LMP", "XB.BRAVOPORT_XBSI:LMP")  # invented: a real Market reads them from your files
REF = "QUILLMERE-230.REFERENCE:LMP"  # the invented placeholder the Market names with no files at hand


def test_the_market_names_the_reference_row_its_files_use(table):
    """The reference row is found by its published suffix, so a file naming another (invented) station still works."""
    other = market.build(DAY, table, reference="ZEBRA-115.REFERENCE:LMP")
    assert other.component("energy").derivation("da_lmp") == "row:ZEBRA-115.REFERENCE:LMP"
    assert other.location("ZEBRA-115.REFERENCE:LMP").area == "ONT"
    with pytest.raises(ValueError, match="REFERENCE:LMP"):
        market.build(DAY, table, reference="ZEBRA-115:LMP")


@pytest.fixture(scope="module")
def m(table):
    return market.build(DAY, table, interties=INTERTIES)


def test_penalties_are_dated_keys_resolved_on_the_day(m, table):
    classes = {c.id: c for c in m.penalty_classes}
    for c in classes.values():
        assert c.band_keys and all(key in table for _, key in c.band_keys)
    for k in dated_keys(m):
        assert k in table
    assert classes["pric.tx_security"].band_keys == ((0.0, "penalties.pric.tx_security_minor"),
                                                     (2.0, "penalties.pric.tx_security_major"))
    assert classes["pric.tx_security"].bands == ((0.0, 2300.0), (2.0, 8000.0))  # filled by resolve


def test_market_on_builds_each_day_and_refuses_before_the_renewed_market(plugin_set, table):
    plugin_set("chatlmp_markets.plugin", "chatlmp_ieso.plugin")
    assert registry.dated("ieso")
    assert registry.on("ieso", DAY).id == "ieso"
    with pytest.raises(registry.MarketRegistryError):
        registry.on("ieso", date(2025, 4, 1))


def test_days_before_the_observed_rows_still_build(table):
    """A row label or column name is dated by the file it was read from; earlier days use those first rows."""
    early = market.build(date(2025, 6, 1), table, interties=INTERTIES)
    assert {a.id for a in early.areas} == {a.id for a in market.build(DAY, table, interties=INTERTIES).areas}
    assert early.component("energy").derivation("da_lmp") == f"row:{REF}"


def test_reference_price_is_derived_except_on_the_intertie_file(m):
    energy = m.component("energy")
    ref = f"row:{m.location(REF).id}"
    assert energy.derivation("da_lmp") == ref and energy.derivation("rt_lmp") == ref
    assert energy.derivation("da_intertie_lmp") is None  # the join stays (residual gap R1)


def test_derive_columns_makes_the_reference_column(m):
    import pandas as pd

    t = datetime(2026, 11, 8, 6, tzinfo=timezone.utc)
    frame = pd.DataFrame([
        {"interval_end": t, "location": REF, "LMP": 40.0, "Energy Loss Price": 0.0,
         "Energy Congestion Price": 0.0},
        {"interval_end": t, "location": "A", "LMP": 37.2, "Energy Loss Price": 2.0, "Energy Congestion Price": -4.8},
    ])
    out = derive_columns(m.components, "da_lmp", "LMP", frame)
    assert out["Reference Price"].tolist() == [40.0, 40.0]


def test_the_nisl_is_one_injection_row_and_no_link_field(m):
    assert not any(x.nisl for x in m.links)
    rows = [g for g in m.injection_rows if g.kind == "nisl"]
    assert len(rows) == 1 and rows[0].delta and rows[0].component == "nisl"
    assert rows[0].limit == rows[0].reverse_limit == "interchange.nisl_limit"
    assert set(rows[0].links) == {x.id for x in m.links}


def test_references_use_the_grammar(m):
    schemes = {u.ref.scheme for u in references(m)}
    assert schemes <= {"key", "series", "registry", "builder"}
    assert {w.members.split(":")[0] for w in m.weight_sets} == {"registry"}
    assert all(w.rule == "input" for w in m.weight_sets)
    assert not any(str(u.text).startswith("nodes.") for u in references(m))


def test_link_limits_resolve_through_the_builders(m, table):
    res = Resolver(table, builders=interchange.builders(m))
    assert not res.unresolved(m, ("builder",))
    link = next(x for x in m.links if x.b == "XASI")
    assert parse_ref(link.limit_ab).scheme == "builder"
    when = datetime(2026, 7, 2, 18, tzinfo=timezone.utc)
    # by stem, or by the published report's own zone names (<ZONE>X export, <ZONE>N import), from your own file
    assert interchange.limit_resolve(m, table, hourly={"xasi.export": 123.0})(link.limit_ab, when) == 123.0
    by_name = interchange.limit_resolve(m, table, hourly={"XASIX": 120.0, "XASIN": 80.0})
    assert (by_name(link.limit_ab, when), by_name(link.limit_ba, when)) == (120.0, 80.0)
    with pytest.raises(ValueError, match="name no link"):
        interchange.limit_resolve(m, table, hourly={"XZSIX": 1.0})(link.limit_ab, when)
    # the tables hold no published limit, so with no hourly value the limit is missing, with how to give it
    with pytest.raises(interchange.MissingLimit, match="DAIntertieSchedLimits2"):
        interchange.limit_resolve(m, table, season="summer")(link.limit_ab, when)


def test_a_published_limit_report_applies_and_names_what_it_leaves_out(m, table):
    """Invented DAIntertieSchedLimits2 rows for one hour (`<ZONE>N` import, `<ZONE>X` export, exports posted
    negative): each link's rows apply as magnitudes, and a joint limit or a zone with no link is named, never applied."""
    from chatlmp_ieso.data import system as SY
    from chatlmp_ieso.data.files import hour_end

    zones = ["XASI", "XBSI", "XASI+XBSI", "XZSI"]
    records = [SY.IntertieLimit(hour_end(DAY, he), 3600, f"{z}{d}", (100.0 + i) * (1 if d == "N" else -1))
               for he in (12, 13) for i, z in enumerate(zones) for d in "NX"]
    hourly, left = interchange.published_hourly(m, records, 13)
    assert set(left) == {"XASI+XBSIN", "XASI+XBSIX", "XZSIN", "XZSIX"} and "joint" in left["XASI+XBSIX"]
    at = interchange.limit_resolve(m, table, hourly=hourly)
    for z in ("XASI", "XBSI"):
        link = next(x for x in m.links if x.b == z)
        assert at(link.limit_ab, hour_end(DAY, 13)) == at(link.limit_ba, hour_end(DAY, 13)) == 100.0 + zones.index(z)


def test_the_nisl_value_is_open_and_a_what_if_must_assume_one(m, table):
    at = interchange.limit_resolve(m, table)
    when = datetime(2026, 7, 2, 18, tzinfo=timezone.utc)
    with pytest.raises(interchange.MissingLimit, match="open"):
        at("interchange.nisl_limit", when)
    assert interchange.limit_resolve(m, table, nisl=700.0)("interchange.nisl_limit", when) == 700.0


def test_orreg_is_a_family_with_one_row_per_region(m, table):
    orreg = next(s for s in m.location_sets if s.id == "ORREG")
    assert orreg.family and orreg.members == "series:ORREG"
    series = {"ORREG": lambda day: {"EAST": ["a", "b"], "WEST": ["c"]},
              "ORREG.REGMin10R": lambda day, region: {"EAST": 100.0, "WEST": 50.0}[region],
              "ORREG.REGMin30R": lambda day, region: 1.0, "ORREG.REGMax10R": lambda day, region: 9.0,
              "ORREG.REGMax30R": lambda day, region: 8.0}
    rows = reserves.regional_requirements(m, Resolver(table, series=series), DAY)
    by = {r.id: r for r in rows}
    assert by["regmin10r:EAST"].quantity == 100.0 and by["regmin10r:WEST"].nodes == frozenset({"c"})
    assert {r.location for r in rows} == {"EAST", "WEST"}


def test_horizons_clock_and_the_day_ahead_carry(m, table):
    rt = {r.id: r for r in m.runs if r.id.startswith("rt.")}
    assert all(r.horizon.key == "timeline.rt.lookahead_intervals" for r in rt.values())
    pd = {r.id: r for r in m.runs if r.id.startswith("pd.")}
    assert all(r.horizon.key.startswith("timeline.pd.lookahead") for r in pd.values())
    assert next(p for p in m.rt_chain if p.id == "pd").carry_da == ("p3",)
    clock = clock_on(m, table, DAY)
    assert clock["da"]["interval_min"] == 60 and clock["rt"]["interval_min"] == 5
    assert clock["da"]["deadlines"]["window_close"] == "10:00" and m.time_base == "EST"


def test_no_v1_workaround_remains_in_the_sources():
    gone = ("in_opt", "nodes.ozp", "nodes.hub", "\"limit_stems\"", "multi_interval_lookahead", "pd_lookahead\"",
            "respect_dam_commitments", "respect_prior_pass", "fix_commitment", "mlf_from_dispatch", "clip_and_resplit",
            "Interface note: `chatlmp_markets")
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text(encoding="utf-8")
        for g in gone:
            assert g not in text, f"{p.name} still names {g}"


def test_the_resolved_market_reads_the_day_given(m, table):
    assert resolve(m, table, date(2026, 1, 1)).penalty_classes  # a day inside the table resolves
    assert Path(table.market).name == "ieso"
