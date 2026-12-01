"""The node registry and matching (`chatlmp_spp.nodes`), on small synthetic files. No real market or map data."""
from __future__ import annotations

import csv
import dataclasses
import io
import json
import zipfile
from datetime import date

import numpy as np
import pandas as pd
import pytest
from chatlmp_markets.nodes.graph import SiteGraph, StationGraph
from chatlmp_markets.nodes.matcher import Anchor, MaskedCodeError, Matcher, MatchConfig, Site, Target

from chatlmp_spp import data
from chatlmp_spp.data.stations import SettlementStation
from chatlmp_spp.nodes import anchors, enode, facilities, lexicon, match, registry, run, sites
from chatlmp_spp.nodes.config import BLIND, CONFIG, MASKED_CODE

SL_HEAD = "EFFECTIVEDATE,TERMINATIONDATE,SETLOCNAME,SETLOCTYPE,ASSET_TYPE,PARENTPNODE,CHILDPNODE,ENODE,NODE_AREA,RESZONE"
OPEN = "12/31/2999 06:00:00"
START = "04/01/2026 05:00:00"


# ---- workbook helper: a real .xlsx, written with the standard library --------------------------------------------
def workbook(rows: list[list[str]], shared: bool = True) -> bytes:
    strings: list[str] = []

    def cell(col: int, row: int, value: str) -> str:
        ref = f"{chr(65 + col)}{row}"
        if not shared:
            return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
        strings.append(value)
        return f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>'

    body = "".join(f'<row r="{i}">' + "".join(cell(j, i, v) for j, v in enumerate(r) if v != "") + "</row>"
                   for i, r in enumerate(rows, 1))
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{body}</sheetData></worksheet>')
        if shared:
            z.writestr("xl/sharedStrings.xml",
                       f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
    return buf.getvalue()


STATION_HEAD = ["SETTLEMENTLOCATION", "EMS_AREA", "EMS_STATION", "PSSE_NUM", "PSSE_NAME", "EMS_KV", "EMS_UNIT", "EMS_MWMAX",
                "TURBINETYPE", "FUELTYPE1", "FUELTYPE2", "INTERCONNECT"]


# ---- the ENODE decoder ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name, sl_type, station, marker, element", [
    ("KOPRALD1", "LOAD", "KOPRA", "LD", "1"),
    ("BRAMTONLD2", "LOAD", "BRAMTON", "LD", "2"),
    ("GREY_OWLLDLDR63", "LOAD", "GREY_OWL", "LD", "LDR63"),
    ("KSTLMR_NUNMESAVO_WIND", "RES", "KSTLMR_N", "UN", "MESAVO_WIND"),
    ("ZEPHYRND4024", "NONBID", "ZEPHYR", "ND", "4024"),
])
def test_decoder_reads_the_station(name, sl_type, station, marker, element):
    d = enode.decode([(name, "AREA", sl_type)])[f"AREA|{name}"]
    assert (d.station, d.marker, d.element) == (station, marker, element)
    assert d.target == f"AREA/{station}"


def test_decoder_uses_a_known_station_for_a_doubtful_split():
    rows = [("PLMDGUNUN1_PLMDG", "CSWS", "RES")]
    assert enode.decode(rows)["CSWS|PLMDGUNUN1_PLMDG"].station == "PLMDGUN"  # alone, it cannot tell
    d = enode.decode(rows, {"CSWS": ["PLMDG"]})["CSWS|PLMDGUNUN1_PLMDG"]
    assert (d.station, d.element, d.ambiguous) == ("PLMDG", "UN1_PLMDG", False)


def test_decoder_learns_a_station_from_another_enode_of_the_area():
    rows = [("QRSTU_LDLDCORVLT", "AREA", "LOAD"), ("QRSTU_LDUN1", "AREA", "RES")]
    assert enode.decode(rows)["AREA|QRSTU_LDLDCORVLT"].station == "QRSTU_LD"


def test_decoder_prefers_the_marker_of_the_location_type():
    assert enode.decode([("MOUNDARYLD1", "A", "LOAD")])["A|MOUNDARYLD1"].station == "MOUNDARY"


def test_decoder_flags_a_split_it_cannot_settle():
    assert enode.decode([("TOLLELDLD1", "A", "LOAD")])["A|TOLLELDLD1"].ambiguous


def test_decoder_keeps_a_name_with_no_marker_and_flags_it():
    d = enode.decode([("PLAINNAME", "A", "RES")])["A|PLAINNAME"]
    assert (d.station, d.marker, d.ambiguous) == ("PLAINNAME", "", True)


# ---- the workbook adapter ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("shared", [True, False])
def test_station_list_reads_a_workbook(shared):
    wb = workbook([STATION_HEAD, ["VOREL", "CSWS", "ACMEGEN", "900001", "XYZ    7", "345", "VOREL_1", "298", "CC", "NG", "", "E"]],
                  shared)
    parsed = data.parse(wb, "spp.sl-station", name="SL_Station.xlsx")
    assert len(parsed.records) == 1
    r = parsed.records[0]
    assert (r.settlement_location, r.ems_area, r.ems_station, r.ems_kv, r.mw_max, r.psse_name) == (
        "VOREL", "CSWS", "ACMEGEN", 345.0, 298.0, "XYZ    7")


def test_the_pss_e_bus_number_is_not_read():
    """SPP's published bus numbers are never joined to a non-public model, so no field can hold one."""
    fields = {f.name for f in dataclasses.fields(SettlementStation)}
    assert "psse_num" not in fields and "psse_number" not in fields
    wb = workbook([STATION_HEAD, ["S1", "A", "B", "900001", "NAME", "138", "1", "10", "T", "F", "", "E"]])
    assert "900001" not in repr(data.parse(wb, "spp.sl-station").records[0])


def test_a_workbook_cell_far_to_the_right_is_refused_not_grown_into_a_grid():
    """The workbook reader built each row as a dense list up to its rightmost cell reference, so a tiny file
    with a cell at column ZZZ on every row (the finder's 772-byte workbook) became 300 rows of 18,278 cells. A reference
    past `_xlsx.MAX_COLUMNS` now refuses the workbook, naming the cell; SPP's station list has twelve columns."""
    from chatlmp_spp.data import _xlsx

    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    head = "".join(f'<c r="{chr(65 + j)}1" t="inlineStr"><is><t>{h}</t></is></c>' for j, h in enumerate(STATION_HEAD))
    far = "".join(f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>ACME_GEN</t></is></c>'
                  f'<c r="ZZZ{i}" t="inlineStr"><is><t>x</t></is></c></row>' for i in range(2, 301))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData><row r="1">{head}</row>{far}</sheetData></worksheet>')
    with pytest.raises(data.FormatError, match="ZZZ2"):
        data.parse(buf.getvalue(), "spp.sl-station")
    assert _xlsx.MAX_COLUMNS >= len(STATION_HEAD)


def test_station_list_refuses_a_workbook_missing_a_column():
    wb = workbook([["SETTLEMENTLOCATION", "EMS_AREA"], ["S", "A"]])
    with pytest.raises(data.FormatError, match="EMS_STATION"):
        data.parse(wb, "spp.sl-station")


def test_station_list_refuses_something_that_is_not_a_workbook():
    with pytest.raises(data.FormatError, match="not a readable workbook"):
        data.parse(b"not a zip", "spp.sl-station")


# ---- constraint text --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, kind, a, b, area_a, area_b, kvs", [
    ("OKGE CSWS:BRIARWDE BRISK_RD:345:2:", "line", "BRIARWDE", "BRISK_RD", "OKGE", "CSWS", (345.0,)),
    ("WAUE:HOLLOWS EASTMORA:115:1:9", "line", "HOLLOWS", "EASTMORA", "WAUE", "WAUE", (115.0,)),
    ("SPS:PIKEY XF PIKEY_230_345:345 230", "transformer", "PIKEY", None, "SPS", None, (345.0, 230.0)),
])
def test_contingent_text(text, kind, a, b, area_a, area_b, kvs):
    f = facilities.contingent(text)
    assert (f.kind, f.a, f.b, f.area_a, f.area_b, f.kvs) == (kind, a, b, area_a, area_b, kvs)


@pytest.mark.parametrize("text", ["BASE", "", "SOMETHING ELSE", "A:B C D:notakv"])
def test_contingent_text_left_out_when_unreadable(text):
    assert facilities.contingent(text) is None


def test_element_text():
    f = facilities.element("LN FARVIEW7 - BELMA_NO 345 kV", "fg", "GRDA", "CSWS")
    assert (f.kind, f.a, f.b, f.area_a, f.area_b, f.kvs) == ("line", "FARVIEW7", "BELMA_NO", "GRDA", "CSWS", (345.0,))
    assert facilities.element("LN GRVL_TMP - KIN_ES").kvs == ()
    x = facilities.element("XFMR BANNER_S - BANNER_S")
    assert (x.kind, x.b) == ("transformer", None)
    assert facilities.element("nonsense") is None


# ---- the lexicon ------------------------------------------------------------------------------------------------
def test_code_names_expands_and_stems():
    assert "WESTORNE" in lexicon.code_names("W_ORNE", "CSWS")
    assert "KELP" in lexicon.code_names("KELP3", "WR")
    assert "S4471" in lexicon.code_names("SUB4471", "OPPD")
    assert "S4471" not in lexicon.code_names("SUB4471", "OKGE")


def test_code_names_keep_a_short_stem_out():
    assert list(lexicon.code_names("AB3", "WR")) == ["AB3"]


def test_a_unit_stem_that_is_another_stations_code_is_not_its_name():
    """The stem without a trailing digit reads the digit as a unit number (`KELP3` is station `KELP`), but an EMS
    code is a station of its own, unique in its area: where the stem is another station's code (`MAPLETN2` beside
    `MAPLETN`, `VARLOW88` beside `VARLOW`, as examples), both stations carried the same exact name
    and graded alike at one site. The stem is now left out when the area has a station by that code; elsewhere, and in
    another area, it stays."""
    pnodes = {"a": pn("a", "WAUE", "MAPLETN2"), "b": pn("b", "WAUE", "MAPLETN"), "c": pn("c", "CSWS", "VARLOW88"),
              "d": pn("d", "WR", "KELP3"), "e": pn("e", "OKGE", "VARLOW2")}
    # VARLOW: a station only a constraint names (the line to VARLOW88 resolves both ends)
    items = [facilities.element("LN VARLOW - VARLOW88", kv=138.0, area_a="CSWS", area_b="CSWS")]
    f = match.facts(pnodes, {}, {}, {}, items, {"WAUE", "CSWS", "WR", "OKGE"})
    assert "MAPLETN" not in f.targets["WAUE/MAPLETN2"].names and "MAPLETN" in f.targets["WAUE/MAPLETN"].names
    assert "CSWS/VARLOW" in f.targets and "VARLOW" not in f.targets["CSWS/VARLOW88"].names
    assert "KELP" in f.targets["WR/KELP3"].names  # no station KELP in WR
    assert "VARLOW" in f.targets["OKGE/VARLOW2"].names  # VARLOW is a CSWS station, not an OKGE one
    assert "MAPLETN" not in lexicon.code_names("MAPLETN2", "WAUE", others={"MAPLETN"})
    assert "KELP" in lexicon.code_names("KELP3", "WR", others={"OTHER"})


def test_site_lexicon_drops_station_words_and_operators():
    assert lexicon.SITES.norm("AEP SWEPCO Linden Road Substation") == "LINDENROAD"
    assert lexicon.SITES.norm("FALKO Interchange") == "FALKO"
    assert lexicon.SITES.norm("Bramble 345kV Substation") == "BRAMBLE"


# ---- EIA anchors ------------------------------------------------------------------------------------------------
def eia(node, plant="1", name="Sample", lon=-98.0, lat=36.0):
    return anchors.EiaRow(plant, name, "G1", node, lon, lat, 50.0, "OK", "Major")


def test_eia_joins_a_registry_string_and_its_mangled_form():
    names = {"MPSMOSS_RDUN1": "MPS/MOSS_RD"}
    built, plant_names, report = anchors.build([eia("MPSMOSS-RDUN1")], names, {}, {}, lexicon.SITES)
    assert {a.target for a in built} == {"MPS/MOSS_RD"}
    assert {a.kind for a in built} == {"position", "locality"}
    assert report["matched"] == 1
    assert plant_names["MPS/MOSS_RD"] == {"SAMPLE": "eia860 1"}


def test_eia_does_not_guess_at_a_node_string_it_cannot_join():
    built, _, report = anchors.build([eia("NOTHING_LIKE_IT")], {"A": "X/Y"}, {}, {}, lexicon.SITES)
    assert built == [] and report["unmatched"] == 1


def test_eia_mangled_form_naming_two_stations_does_not_join():
    names = {"AB_C": "X/ONE", "ABC": "X/TWO"}
    assert anchors.loose_names(names) == {}


def test_eia_gives_a_site_anchor_from_the_plant_code_key():
    built, _, report = anchors.build([eia("P")], {"P": "A/S"}, {"1": "S7"}, {"S7": (-98.01, 36.0)}, lexicon.SITES)
    site = [a for a in built if a.kind == "site"]
    assert [a.site for a in site] == ["S7"] and report["site_anchor_kinds"] == {"osm_ref": 1}


def test_eia_gives_a_site_anchor_only_for_an_unrivalled_yard():
    one = {"S1": (-98.0, 36.0)}
    assert [a.source for a in anchors.build([eia("P")], {"P": "A/S"}, {}, one, lexicon.SITES)[0] if a.kind == "site"] == ["eia860-position"]
    two = {"S1": (-98.0, 36.0), "S2": (-98.0, 36.005)}
    assert not [a for a in anchors.build([eia("P")], {"P": "A/S"}, {}, two, lexicon.SITES)[0] if a.kind == "site"]


def test_every_eia_record_is_hidden_from_the_blind_holdout():
    built, names, _ = anchors.build([eia("P")], {"P": "A/S"}, {"1": "S7"}, {"S7": (-98.0, 36.0)}, lexicon.SITES)
    assert all(a.source.startswith(BLIND) for a in built) and built
    assert all(s.startswith(BLIND) for v in names.values() for s in v.values())


# ---- masked offer codes (never attributed to a unit) --------------------------------------------------------------
@pytest.mark.parametrize("code", ["1_ABC123", "0_DEF456"])
def test_a_masked_offer_code_is_refused(code):
    with pytest.raises(MaskedCodeError):
        Matcher([Target(code, {"X": "code"})], [], config=CONFIG)
    with pytest.raises(MaskedCodeError):
        match.run(match.Facts({"A/B": Target("A/B", {code: "code"})}, [], {}, __import__("collections").Counter()), [],
                  SiteGraph.from_tables([], []), [])


@pytest.mark.parametrize("code", ["1_ABC123", "0_DEF456"])
def test_an_anchor_or_a_curated_row_on_a_masked_code_is_refused_in_the_run(code):
    """The shared masked-code guards, held through SPP's own `match.run`: the guard checked targets
    only, so an anchor keyed by a masked code, or a curated decision on one, reached the matcher. Both are refused now."""
    facts, ss, graph, an = ring(n=30)
    with pytest.raises(MaskedCodeError):
        match.run(facts, ss, graph, [*an, Anchor(code, "site", ss[0].lon, ss[0].lat, site="S0", source="test-record")], CFG)
    curated = {code: {"target": code, "action": "match", "site": "S0", "lon": ss[0].lon, "lat": ss[0].lat, "site_name": "x",
                      "note": None, "provenance": "owner-curated", "decided_at": "2026-11-08"}}
    with pytest.raises(MaskedCodeError):
        match.run(facts, ss, graph, an, CFG, curated)


def test_the_masked_pattern_does_not_catch_a_station_code():
    import re

    for code in ("KOPRA", "SUB4471", "81_ORNE", "1_ABC"):
        assert not re.fullmatch(MASKED_CODE, code)


def test_nothing_in_the_package_opens_an_offer_file():
    """Masked offers have no route into matching: the nodes modules name no offer product or adapter."""
    import pathlib

    import chatlmp_spp.nodes as pkg

    for path in pathlib.Path(pkg.__file__).parent.glob("*.py"):
        text = path.read_text()
        assert "energy-offers" not in text and "data.offers" not in text and "import offers" not in text, path.name


# ---- the registry --------------------------------------------------------------------------------------------------
def write_market_files(tmp) -> dict:
    sl = "\n".join([SL_HEAD,
                    f"{START},{OPEN},ACME_LOAD,LOAD,LOAD,ACME_LA,OKGEKOPRALD1,KOPRALD1,OKGE,4",
                    f"{START},{OPEN},ACME_LOAD,LOAD,LOAD,ACME_LA,OKGEKOPRALD2,KOPRALD2,OKGE,4",
                    f"{START},{OPEN},ACME_GEN,RES,GEN,ACME_GEN_RA,OKGECORVAUNG1,CORVAUNG1,OKGE,4",
                    f"{START},{OPEN},ACMEW_LD,LOAD,LOAD,ACMEW_LA,WACMWESTLD1,WESTLD1,WACM,21",
                    f"{START},{OPEN},HUB1,HUB,Not an Asset,HUB1_H,OKGEKOPRALD1,KOPRALD1,OKGE,4"]) + "\n"  # in the file's shape
    hubs = "Settlement Location Name,Parent PNode,Child PNode,Weighting Factor,Settlement Location Type,BAA\n" \
           "HUB1,HUB1_H,OKGEKOPRALD1,1,HUB,SPP\n"
    ifaces = "Settlement Location Name,Parent PNode,Child PNode,Weighting Factor,Settlement Location Type,BAA\n" \
             "NBR1,NBR1_X,OKGECORVAUNG1,1,INT,SPP\n"
    paths = {"registry": tmp / "SL_to_Pnode_to_Zone_with_Area.csv", "hubs": tmp / "Hub_Definitions.csv",
             "interfaces": tmp / "Interface_Definitions.csv", "stations": tmp / "SL_Station.xlsx"}
    paths["registry"].write_text(sl)
    paths["hubs"].write_text(hubs)
    paths["interfaces"].write_text(ifaces)
    paths["stations"].write_bytes(workbook([STATION_HEAD, ["ACME_GEN", "OKGE", "CORVA", "1", "CORVA1", "138", "G1", "80", "GT", "NG", "",
                                                           "E"]]))
    return paths


def test_registry_is_dated_and_holds_the_station_and_voltage(tmp_path):
    p = write_market_files(tmp_path)
    b = registry.build(*registry.read_files(p["registry"], p["hubs"], p["interfaces"], p["stations"]), date(2026, 11, 7))
    day = date(2026, 11, 7)
    n = b.registry.node("OKGECORVAUNG1", day)
    assert (n.station, n.kv, n.area, n.name) == ("OKGE/CORVA", 138.0, "OKGE", "CORVAUNG1")
    assert b.registry.node("OKGEKOPRALD1", day).kv is None
    assert b.registry.weights("HUB1", day) == {"OKGEKOPRALD1": 1.0}
    with pytest.raises(KeyError):
        b.registry.node("OKGEKOPRALD1", date(2026, 3, 31))
    assert b.report["generator_list_checked"] == 1 and b.report["generator_list_agree"] == 1
    assert b.pnodes["WACMWESTLD1"].east is False and b.pnodes["OKGEKOPRALD1"].east is True


def test_registry_csvs_load_back_through_the_shared_reader(tmp_path):
    from chatlmp_markets.nodes.registry import load

    p = write_market_files(tmp_path)
    b = registry.build(*registry.read_files(p["registry"], p["hubs"], p["interfaces"], p["stations"]), date(2026, 11, 7))
    registry.write(b.registry, tmp_path / "r", {"OKGECORVAUNG1": (-98.1, 36.2)})
    again = load(tmp_path / "r", "spp")
    node = again.node("OKGECORVAUNG1", date(2026, 11, 7))
    assert (node.lon, node.lat, node.station) == (-98.1, 36.2, "OKGE/CORVA")
    assert again.node("OKGEKOPRALD1", date(2026, 11, 7)).lon is None
    assert again.weights("HUB1", date(2026, 11, 7)) == {"OKGEKOPRALD1": 1.0}


# ---- the facts --------------------------------------------------------------------------------------------------
def pn(pnode, area, station, zone="4", sl="LOAD"):
    return registry.Pnode(pnode, "SL", sl, "LOAD", area, zone, pnode, f"{area}/{station}", station, "LD", False)


def test_the_served_areas_are_read_from_your_registry_never_shipped():
    """The East slice's EMS areas (the `served` argument of `match.facts`) are the areas of the East pnodes in your own
    registry file: the package holds no list of SPP's area codes."""
    from chatlmp_spp.nodes import run

    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "CSWS", "KOPRA"), "w": pn("w", "WACM", "WEST", zone="21")}
    assert run.served_areas(pnodes) == {"OKGE", "CSWS"}


def test_facts_makes_one_target_per_station_and_leaves_the_west_out():
    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "OKGE", "CORVA"), "w": pn("w", "WACM", "WEST", zone="21")}
    f = match.facts(pnodes, {}, {}, {}, [], {"OKGE"})
    assert set(f.targets) == {"OKGE/CORVA"} and len(f.pnodes_at["OKGE/CORVA"]) == 2


def test_facts_reads_edges_and_voltages():
    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "CSWS", "BRISK")}
    items = [facilities.contingent("OKGE CSWS:CORVA BRISK:345:1:")]
    f = match.facts(pnodes, {}, {}, {}, items, {"OKGE", "CSWS"})
    assert f.edges == [("OKGE/CORVA", "CSWS/BRISK", 345.0, None, "contingent")]
    assert f.targets["OKGE/CORVA"].kvs == frozenset({345.0}) and f.mentions["CSWS/BRISK"] == 1


def test_facts_makes_a_target_for_a_station_only_the_constraints_name():
    pnodes = {"a": pn("a", "OKGE", "CORVA")}
    f = match.facts(pnodes, {}, {}, {}, [facilities.contingent("OKGE:CORVA SWITCHYD:138:1:")], {"OKGE"})
    assert f.targets["OKGE/SWITCHYD"].origin == match.ORIGIN_CONSTRAINT


def test_facts_does_not_invent_a_station_in_a_foreign_area():
    pnodes = {"a": pn("a", "OKGE", "CORVA")}
    f = match.facts(pnodes, {}, {}, {}, [facilities.contingent("OKGE EES:CORVA FOREIGN:345:1:")], {"OKGE"})
    assert "EES/FOREIGN" not in f.targets and f.edges == []


def test_facts_takes_a_line_voltage_from_a_row_that_states_it():
    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "OKGE", "BRISK")}
    items = [facilities.element("LN CORVA - BRISK"), facilities.contingent("OKGE:CORVA BRISK:161:1:")]
    f = match.facts(pnodes, {}, {}, {}, items, {"OKGE"})
    assert len(f.edges) == 2 and {e[2] for e in f.edges} == {161.0}


def test_facts_leaves_a_line_with_no_voltage_out():
    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "OKGE", "BRISK")}
    f = match.facts(pnodes, {}, {}, {}, [facilities.element("LN CORVA - BRISK")], {"OKGE"})
    assert f.edges == [] and f.report["line_no_kv"] == 1


def test_facts_resolves_a_monitored_line_only_when_the_station_is_unique():
    pnodes = {"a": pn("a", "OKGE", "CORVA"), "b": pn("b", "CSWS", "BRISK"), "c": pn("c", "WR", "BRISK")}
    items = [facilities.element("LN CORVA - BRISK", kv=138.0)]
    assert match.facts(pnodes, {}, {}, {}, items, {"OKGE", "CSWS", "WR"}).edges == []
    pnodes.pop("c")
    assert len(match.facts(pnodes, {}, {}, {}, items, {"OKGE", "CSWS"}).edges) == 1


# ---- the run, on a network the rule can measure -------------------------------------------------------------------
def ring(n=90, open_at=(80, 81, 82)):
    """`n` stations round a ring, each with an exact-name site and a 138 kV line to the next. All but `open_at` have a
    site anchor, so a blind holdout has something to measure and each open station has placed neighbours."""
    names = [f"STATION{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(n)]
    ts = [Target(f"A/{x}", {x: "code"}, frozenset({138.0}), "A", "A") for x in names]
    ss = [Site(f"S{i}", -100 + 0.1 * i, 35.0, (138.0,), {x: "osm"}, x, graph_key=f"S{i}") for i, x in enumerate(names)]
    edges = [(f"A/{names[i]}", f"A/{names[(i + 1) % n]}", 138.0) for i in range(n)]
    buses = [(f"S{i}", 138.0, "station") for i in range(n)]
    lines = [(i, (i + 1) % n, 9.0) for i in range(n)]
    an = [Anchor(f"A/{names[i]}", "site", ss[i].lon, ss[i].lat, site=f"S{i}", source="test-record", row=str(i))
          for i in range(n) if i not in open_at]
    facts = match.Facts({t.id: t for t in ts}, edges, {}, __import__("collections").Counter())
    return facts, ss, SiteGraph.from_tables(buses, lines), an


CFG = MatchConfig(ref_lat=35.0, primary_sources=("osm",), blind_sources=MatchConfig.blind_sources,
                  masked_patterns=(MASKED_CODE,))


def test_run_places_what_the_rule_allows_once_the_holdout_opens():
    facts, ss, graph, an = ring()
    out = match.run(facts, ss, graph, an, CFG)
    assert out.gate["ok"] is True, out.gate
    assert out.accepted["A/STATIONDC"]["site"] == "S80"
    placed = [t for t in out.accepted if out.accepted[t]["how"] == "matcher"]
    assert placed, "a named station beside placed neighbours is accepted"
    for t in placed:
        idx = next(i for i, s in enumerate(ss) if t.endswith(s.name))
        assert out.accepted[t]["site"] == f"S{idx}"
        assert out.accepted[t]["p"] >= 0.97


def near_miss_ring(n=100, k=10):
    """`ring(n)` with one near miss: anchored station `k`'s own yard loses its name, and a yard 0.8 km away (inside
    `right_km`, 1.5 km) carries it, linked to the same neighbours. Blind, the pass picks that other yard."""
    facts, ss, graph, an = ring(n=n, open_at=(n - 3, n - 2, n - 1))
    name = ss[k].name
    ss[k] = dataclasses.replace(ss[k], names={"ZZZQQQWW": "osm"}, name="ZZZQQQWW")
    decoy = Site("D", ss[k].lon + 0.009, ss[k].lat, (138.0,), {name: "osm"}, name, graph_key="D")
    buses = [(f"S{i}", 138.0, "station") for i in range(n)] + [("D", 138.0, "station")]
    lines = [(i, (i + 1) % n, 9.0) for i in range(n)] + [(n, k - 1, 9.0), (n, k + 1, 9.0)]
    return facts, ss + [decoy], SiteGraph.from_tables(buses, lines), an, f"A/{name}"


def test_a_near_miss_is_wrong_and_one_wrong_in_97_keeps_the_gate_shut():
    """Two fixes in the shared matcher, held here through SPP's own `match.run`. First: the holdout counted another yard
    within `right_km` as right even when the reference names its own site. Second: the gate compared the precision
    rounded to three places with 0.99, so one wrong in 96 to 199 accepts opened it. Here one near miss in 97 accepts is wrong (96/97 = 0.98969, which rounds to
    0.990) and the gate stays shut, so nothing is auto-accepted. On the old shared code both faults together read 97/97
    and opened it. SPP's own threshold, p >= 0.97, does not reach this near miss (p 0.85 with the anchor in view), so the
    run here lowers only `accept`, to 0.95, where it is accepted."""
    facts, ss, graph, an, near = near_miss_ring()
    out = match.run(facts, ss, graph, an, dataclasses.replace(CFG, accept=0.95))
    row = out.holdout["all"]["blind"]["0.95"]
    assert (row["accepted"], row["right"], row["near"]) == (97, 96, 1), row
    assert [w["target"] for w in out.holdout["wrong"] if w["near"]] == [near]
    assert out.gate["ok"] is False and "96/97" in out.gate["why"], out.gate
    assert not [t for t, a in out.accepted.items() if a["how"] in ("matcher", "anchor")]


def test_a_shut_gate_places_nothing_and_says_which_stations_only_it_holds():
    facts, ss, graph, an = ring(n=30, open_at=(20, 21))
    out = match.run(facts, ss, graph, an, CFG)
    assert out.gate["ok"] is not True and not out.accepted
    assert {why["hold"] for why in out.open.values()} <= set(match.HOLDS)


def test_a_station_with_no_name_on_the_map_is_queued_not_guessed():
    facts, ss, graph, an = ring()
    facts.targets["A/ORPHAN"] = Target("A/ORPHAN", {"ZZZZZZZ": "code"}, frozenset({138.0}), "A", "A")
    out = match.run(facts, ss, graph, an, CFG)
    assert "A/ORPHAN" not in out.accepted
    assert out.open["A/ORPHAN"]["hold"] == "no-candidate"


def test_a_curated_decision_comes_first_and_a_rejected_site_is_not_used():
    facts, ss, graph, an = ring()
    target, other = "A/STATIONDC", "A/STATIONDD"
    decisions = {target: {"target": target, "action": "match", "site": "S81", "lon": ss[81].lon, "lat": ss[81].lat,
                          "site_name": "by hand", "note": None, "provenance": "owner-curated", "decided_at": "2026-11-08"},
                 other: {"target": other, "action": "reject", "prior_site": "S81", "prior_lon": ss[81].lon, "prior_lat": ss[81].lat,
                         "provenance": "owner-curated", "decided_at": "2026-11-08"}}
    out = match.run(facts, ss, graph, an, CFG, decisions)
    assert out.accepted[target]["how"] == "curated" and out.accepted[target]["site"] == "S81"
    assert other not in out.accepted


# ---- the file route ---------------------------------------------------------------------------------------------
def network_files(tmp) -> dict:
    """A two-station slice: the files `sites.load` reads."""
    core = tmp / "core"
    (core / "extract").mkdir(parents=True)
    slice_dir = tmp / "slice"
    slice_dir.mkdir()
    pd.DataFrame({"node": ["S1", "P1", "S2"], "kv": [138.0, 138.0, 138.0], "x": [0.0, 1.0, 2.0], "y": [0.0, 1.0, 2.0],
                  "lon": [-98.0, -97.9, -97.8], "lat": [36.0, 36.0, 36.0], "name": ["a", "b", "c"],
                  "kind": ["station", "junction", "station"]}).to_parquet(core / "buses.parquet")
    pd.DataFrame({"f": [0, 1], "t": [1, 2], "kind": ["line", "line"], "km": [5.0, 6.0]}).to_parquet(core / "branches.parquet")
    pd.DataFrame({"key": ["S1", "S2"], "name": ["Corva Substation", None], "osm_ids": [[1], [2]], "x": [0.0, 2.0], "y": [0.0, 2.0],
                  "kvs": [[138.0], [138.0]], "tags": ["", ""], "operators": ["", ""]}).to_parquet(core / "stations.parquet")
    import shapely

    pd.DataFrame({"osm_id": [9], "name": ["Near Plant"], "source": ["gas"], "output": [""], "output_mw": [1.0], "operator": [""],
                  "wkb": [shapely.to_wkb(shapely.Point(2.0, 2.0))]}).to_parquet(core / "extract" / "plants.parquet")
    pd.DataFrame({"key": ["S1", "S2"], "kind": ["station", "station"], "name": [None, None], "lon": [-98.0, -97.8], "lat": [36.0, 36.0],
                  "area": ["SPP", "MISO"], "sub": [None, None], "tier": ["operator", "record"], "confidence": [0.7, 0.9],
                  "sources": ["", ""], "conflict": ["", ""], "evidence": ["", ""]}).to_parquet(tmp / "decisions.parquet")
    (slice_dir / "case.json").write_text(json.dumps({"bus_lon": [-98.0, -97.9, -97.8], "bus_lat": [36.0, 36.0, 36.0]}))
    bus = np.zeros((3, 13))
    bus[:, 9] = 138.0
    np.savez(slice_dir / "case.npz", bus=bus)
    return {"slice": slice_dir, "core": core, "decisions": tmp / "decisions.parquet"}


def test_sites_load_from_a_slice_and_its_core(tmp_path):
    p = network_files(tmp_path)
    n = sites.load(p["slice"], p["core"], p["decisions"])
    assert [s.id for s in n.sites] == ["S1", "S2"]
    first = n.sites[0]
    assert first.names == {"CORVA": "osm"} and first.in_footprint is True
    second = n.sites[1]
    assert second.names == {"NEAR": "osm-plant"}, "the plant within a kilometre names the yard"
    assert second.in_footprint is False, "a firm record puts this station in another market"
    assert n.graph.reach("S1", 138.0)["S2"][0] == 1, "one site-hop, through the junction"


def test_sites_refuse_a_slice_bus_the_core_does_not_have(tmp_path):
    p = network_files(tmp_path)
    (p["slice"] / "case.json").write_text(json.dumps({"bus_lon": [-90.0, -97.9, -97.8], "bus_lat": [36.0, 36.0, 36.0]}))
    with pytest.raises(ValueError, match="no core bus"):
        sites.load(p["slice"], p["core"], p["decisions"])


def whole_run_inputs(tmp_path) -> dict:
    """Every input `run.execute` reads, as files: the registry, a two-station slice, one EIA-860 row, flowgates and a
    binding-constraint file."""
    p = write_market_files(tmp_path)
    p.update(network_files(tmp_path))
    with open(tmp_path / "eia.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Plant Code", "Plant Name", "Generator ID", "RTO/ISO LMP Node Designation", "Longitude", "Latitude",
                    "Nameplate Capacity (MW)", "State", "County"])
        w.writerow(["7", "Corva", "G1", "OKGECORVAUNG1", "-98.0", "36.0", "80", "OK", "Corva"])
    (tmp_path / "evidence.csv").write_text("station,area,sub,source,tier,weight,detail\nS1,SPP,,eia860-ref,record,80,EIA-860 plant 7 Corva\n")
    (tmp_path / "fg.csv").write_text('"IDC","Flowgate","Owner","Type","From Area","From_Name","To Area","To_Name","Voltage","Element"\n'
                                     '"1","F1","OKGE","X","OKGE","CORVA","OKGE","KOPRA","138","LN CORVA - KOPRA 138 kV"\n')
    (tmp_path / "tfg.csv").write_text('"Flowgate","IDC","Owner","Type","To Area","From Area","Element"\n'
                                      '"T1","2","OKGE","X","OKGE","OKGE","LN CORVA - KOPRA 138 kV"\n')
    (tmp_path / "bc.csv").write_text("Interval,GMTIntervalEnd,Constraint Name,Constraint Type,NERCID,State,Shadow Price,"
                                     "Monitored Facility,Contingent Facility, Contingency Name,Interconnect\n"
                                     "11/07/2026 01:00:00,11/07/2026 07:00:00,C1,MA,,BINDING,1.0,LN CORVA - KOPRA,"
                                     "OKGE:CORVA KOPRA:138:1:9,1,E\n")
    return {**p, "eia860": [tmp_path / "eia.csv"], "flowgates": tmp_path / "fg.csv", "temp_flowgates": tmp_path / "tfg.csv",
            "constraints": [{"path": tmp_path / "bc.csv", "market": "da"}], "evidence": tmp_path / "evidence.csv",
            "as_of": "2026-11-07"}


def test_the_whole_run_writes_every_output_from_files(tmp_path, monkeypatch):
    cfg = whole_run_inputs(tmp_path)
    monkeypatch.setenv("CHATLMP_MARKETS_CURATION", str(tmp_path / "cur"))
    out = tmp_path / "out"
    s = run.execute(cfg, out)
    for name in ("match_table.csv", "pnode_match.csv", "queue.csv", "suggestions.csv", "holdout.json", "summary.json",
                 "registry/nodes.csv", "registry/aggregates.csv", "registry/memberships.csv"):
        assert (out / name).is_file(), name
    assert s["gate"]["ok"] is not True, "two stations measure nothing, so nothing may be accepted"
    assert s["coverage"]["pnodes"]["out_of_slice"] == 1, "the West pnode"
    pn_rows = pd.read_csv(out / "pnode_match.csv")
    assert set(pn_rows.loc[pn_rows.area == "WACM", "status"]) == {"out-of-slice"}
    assert set(pn_rows.loc[pn_rows.area == "OKGE", "status"]) == {"queue"}
    q = pd.read_csv(out / "queue.csv")
    assert {"OKGE/CORVA", "OKGE/KOPRA"} <= set(q.target) and q["hold"].notna().all()


def test_an_eia_row_naming_a_settlement_location_of_several_stations_anchors_none(tmp_path, monkeypatch):
    """The run mapped a settlement location's name to its first child pnode's station, so an EIA-860 row naming
    a load area that spans many stations anchored its plant to whichever was listed first, a false
    anchor used as holdout truth. A registry string now joins only when every pnode it names sits at one station; the
    others are counted in the summary. A one-station settlement location still joins."""
    cfg = whole_run_inputs(tmp_path)
    reg = cfg["registry"]
    reg.write_text(reg.read_text() + "\n".join([
        f"{START},{OPEN},ACME_TWO,LOAD,LOAD,ACME_TWO_P,OKGECORVALD3,CORVALD3,OKGE,4",
        f"{START},{OPEN},ACME_TWO,LOAD,LOAD,ACME_TWO_P,OKGEKOPRALD3,KOPRALD3,OKGE,4",
        f"{START},{OPEN},ACME_ONE,LOAD,LOAD,ACME_ONE_P,OKGEKOPRALD4,KOPRALD4,OKGE,4"]) + "\n")
    with open(cfg["eia860"][0], "a", newline="") as f:
        w = csv.writer(f)
        w.writerow(["8", "Far Wind", "W1", "ACME_TWO", "-99.5", "37.5", "100", "OK", "Woods"])
        w.writerow(["9", "Near Load", "L1", "ACME_ONE", "-97.8", "36.0", "5", "OK", "Corva"])
    monkeypatch.setenv("CHATLMP_MARKETS_CURATION", str(tmp_path / "cur"))
    s = run.execute(cfg, tmp_path / "out")
    assert "ACME_TWO" in s["eia860"]["unmatched_examples"]
    assert s["eia860"]["registry_names_on_several_stations"] >= 2  # ACME_TWO and its parent pnode
    names, _ = run.registry_names(registry.build(*registry.read_files(cfg["registry"], cfg["hubs"], cfg["interfaces"],
                                                                     cfg["stations"]), date(2026, 11, 7)),
                                  registry.read_files(cfg["registry"], cfg["hubs"], cfg["interfaces"], cfg["stations"])[0])
    assert "ACME_TWO" not in names and "ACME_TWO_P" not in names
    assert names["ACME_ONE"] == "OKGE/KOPRA" and names["OKGECORVALD3"] == "OKGE/CORVA"


@pytest.mark.parametrize("actor", ["owner", "agent-curator"])
def test_only_a_persons_curated_placement_becomes_a_registry_coordinate(tmp_path, monkeypatch, actor):
    """`curation.effective` places an agent's decision like the owner's, and the run wrote every accepted
    coordinate into `registry/nodes.csv`, whose rows say `spp modeling-reports`: an agent's placement became the
    registry's coordinate. The guide's rule is a coordinate only from the auto-accept rule or a person's decision, so an
    agent-curated placement now waits in the queue (hold `agent-placed`, its site as the evidence) with no coordinate."""
    from chatlmp_markets.nodes.curation import CurationStore

    from chatlmp_spp.files import curation_dir

    cfg = whole_run_inputs(tmp_path)
    monkeypatch.setenv("CHATLMP_MARKETS_CURATION", str(tmp_path / "cur"))
    CurationStore(curation_dir()).decide([{"target": "OKGE/CORVA", "action": "match", "site": "S1", "lon": -98.0,
                                             "lat": 36.0, "site_name": "Corva Substation"}], actor=actor)
    out = tmp_path / "out"
    run.execute(cfg, out)
    nodes = pd.read_csv(out / "registry" / "nodes.csv").set_index("id")
    table = pd.read_csv(out / "match_table.csv")
    q = pd.read_csv(out / "queue.csv").set_index("target")
    if actor == "owner":
        assert (nodes.loc["OKGECORVAUNG1", "lon"], nodes.loc["OKGECORVAUNG1", "lat"]) == (-98.0, 36.0)
        assert list(table.loc[table.target == "OKGE/CORVA", "how"]) == ["curated"] and "OKGE/CORVA" not in q.index
    else:
        assert pd.isna(nodes.loc["OKGECORVAUNG1", "lon"]) and pd.isna(nodes.loc["OKGECORVAUNG1", "lat"])
        assert "OKGE/CORVA" not in set(table.get("target", ()))
        assert q.loc["OKGE/CORVA", "hold"] == "agent-placed" and q.loc["OKGE/CORVA", "anchor_site"] == "S1"
        assert "agent-curator" in q.loc["OKGE/CORVA", "reason"]


def test_the_inputs_file_must_name_every_input(tmp_path):
    p = tmp_path / "i.yaml"
    p.write_text("as_of: 2026-11-07\n")
    with pytest.raises(SystemExit, match="missing"):
        run.main(["--inputs", str(p), "--out", str(tmp_path / "o")])


def test_the_market_finds_a_built_registry_in_its_data_root(tmp_path, monkeypatch):
    from chatlmp_markets.nodes.registry import load

    from chatlmp_spp.backcast.data import SppData

    from chatlmp import config

    monkeypatch.setattr(config, "DATA", tmp_path / "data")
    d = SppData(tmp_path)
    assert d.nodes_dir() is None and "not built" in d.no_data_reason("nodes_dir")
    p = write_market_files(tmp_path)
    b = registry.build(*registry.read_files(p["registry"], p["hubs"], p["interfaces"], p["stations"]), date(2026, 11, 7))
    folder = tmp_path / "data" / "spp" / "nodes"  # never under data/markets/spp, which a release fetch replaces
    registry.write(b.registry, folder)
    assert d.nodes_dir() == folder
    assert load(d.nodes_dir(), "spp").node("OKGECORVAUNG1", date(2026, 11, 7)).station == "OKGE/CORVA"


def test_graph_edges_are_usable_by_the_shared_station_graph():
    assert len(StationGraph([("A/X", "A/Y", 345.0, None, "s")])) == 1
