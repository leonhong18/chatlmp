"""Malformed-file fuzzing: truncated files, reordered columns and elements, repeated or missing hours
and intervals, bad cells and wrong names. A malformed file must fail loudly (`ParseError`) or, parsed with
`strict=False`, come back with its issues listed; never as silently wrong records."""
from __future__ import annotations

import random
import re

import pytest
import synthetic as S

from chatlmp_ieso import data
from chatlmp_ieso.data import constraints as C
from chatlmp_ieso.data import prices as P
from chatlmp_ieso.data import system as Y
from chatlmp_ieso.data.files import ParseError

DA = "PUB_DAHourlyEnergyLMP_20261106_v1.csv"
RT = "PUB_RealtimeEnergyLMP_2026110612_v12.csv"
FX = S.fixtures()


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return p


def lines(name):
    return FX[name].split("\r\n")[:-1]


def csv_text(ls):
    return "".join(x + "\r\n" for x in ls)


def block_ends(name):
    """Byte offsets where a whole location block ends (the only cuts a file alone cannot reveal)."""
    ls, out, pos = lines(name), set(), 0
    col = ls[1].split(",").index("Pricing Location")
    for i, line in enumerate(ls):
        pos += len(line.encode()) + 2
        nxt = ls[i + 1] if i + 1 < len(ls) else None
        if i >= 2 and (nxt is None or nxt.split(",")[col] != line.split(",")[col]):
            out.add(pos)
    return out


@pytest.mark.parametrize("name", [DA, RT, "PUB_DAHourlyORLMP_20261106.csv"])
def test_truncated_csv_fails_or_is_a_prefix_of_whole_locations(tmp_path, name):
    raw = FX[name].encode()
    adapter = data.adapter_for(name)
    full = adapter(write(tmp_path, name, raw))
    loc_order = list(dict.fromkeys(r.location for r in full.records))
    ends = block_ends(name)
    rng = random.Random(7)
    cuts = sorted(set(rng.sample(range(1, len(raw)), 400)) | ends | {1, 10, len(raw) - 1})
    for cut in cuts:
        if cut >= len(raw):
            continue
        p = write(tmp_path, name, raw[:cut])
        try:
            got = adapter(p)
        except ParseError:
            continue
        if not raw[cut:].strip():  # only the last line end was cut: nothing is lost
            assert got.records == full.records
            continue
        assert cut in ends or (cut + 1 in ends and raw[cut:cut + 1] == b"\n"), f"a cut at byte {cut} parsed"
        locs = list(dict.fromkeys(r.location for r in got.records))
        assert locs == loc_order[:len(locs)] and len(locs) < len(loc_order)
        assert got.records == full.records[:len(got.records)]


@pytest.mark.parametrize("name", ["PUB_DAHourlyIntertieLMP_20261106.xml", "PUB_DAConstrShadowPrices_20261101_v1.xml",
                                  "PUB_RealtimeConstrShadowPrices_20261101_v2.xml", "PUB_DATotals_20261106.xml",
                                  "PUB_GenOutputCapability_20261106_v24.xml"])
def test_truncated_xml_always_fails(tmp_path, name):
    raw = FX[name].encode()
    adapter = data.adapter_for(name)
    rng = random.Random(11)
    end = raw.rindex(b"</")  # a cut inside the closing tag of the root
    for cut in sorted(set(rng.sample(range(1, end), 200)) | {1, end}):
        with pytest.raises(ParseError):
            adapter(write(tmp_path, name, raw[:cut]))


@pytest.mark.parametrize("name", [DA, RT, "PUB_DAHourlyORLMP_20261106.csv", "PUB_RealtimeORLMP_2026110612.csv"])
def test_reordered_columns_parse_to_the_same_records(tmp_path, name):
    ls = lines(name)
    want = data.adapter_for(name)(write(tmp_path, name, FX[name])).records
    rng = random.Random(3)
    for _ in range(5):
        cols = ls[1].split(",")
        order = list(range(len(cols)))
        rng.shuffle(order)
        out = [ls[0]] + [",".join(line.split(",")[i] for i in order) for line in ls[1:]]
        assert data.adapter_for(name)(write(tmp_path, name, csv_text(out))).records == want


def test_reordered_rows_and_elements_parse_to_the_same_records(tmp_path):
    ls = lines(DA)
    body = ls[2:]
    random.Random(5).shuffle(body)
    got = P.energy_lmp(write(tmp_path, DA, csv_text(ls[:2] + body)))
    want = P.energy_lmp(write(tmp_path, "PUB_DAHourlyEnergyLMP_20261106.csv", FX[DA]))
    assert sorted(got.records, key=repr) == sorted(want.records, key=repr)
    name = "PUB_DAHourlyIntertieLMP_20261106.xml"
    swapped = re.sub(r"<DeliveryHour>(\d+)</DeliveryHour>\n<LMP>([^<]*)</LMP>",
                     r"<LMP>\2</LMP>\n<DeliveryHour>\1</DeliveryHour>", FX[name])
    assert swapped != FX[name]
    assert P.intertie_lmp(write(tmp_path, name, swapped)).records == \
        P.intertie_lmp(write(tmp_path, "PUB_DAHourlyIntertieLMP_20261106.xml", FX[name])).records


@pytest.mark.parametrize("name", [DA, RT])
def test_repeated_hour_or_interval_fails(tmp_path, name):
    ls = lines(name)
    with pytest.raises(ParseError, match="repeats"):
        data.adapter_for(name)(write(tmp_path, name, csv_text(ls[:10] + [ls[9]] + ls[10:])))


@pytest.mark.parametrize("name", [DA, RT])
def test_missing_hour_or_interval_fails_strict_and_is_listed_otherwise(tmp_path, name):
    ls = lines(name)
    p = write(tmp_path, name, csv_text(ls[:12] + ls[13:]))
    adapter = data.adapter_for(name)
    with pytest.raises(ParseError, match="missing hour|intervals"):
        adapter(p)
    got = adapter(p, strict=False)
    assert got.issues and len(got.records) == len(ls) - 3


def test_missing_reference_row_is_an_issue(tmp_path):
    ls = [x for x in lines(DA) if not (x.startswith("7,") and S.REFERENCE in x)]
    p = write(tmp_path, DA, csv_text(ls))
    with pytest.raises(ParseError, match="no reference row|missing hour"):
        P.energy_lmp(p)
    got = P.energy_lmp(p, strict=False)
    assert any("no reference row" in i for i in got.issues)
    assert [r.reference for r in got.records if r.interval_end.hour == 12] == [None] * (len(S.NODES) - 1)


@pytest.mark.parametrize("mutate,match", [
    (lambda ls: ls[1:], "CREATED AT"),
    (lambda ls: [ls[0].replace("2026/11/06", "2026/11/07")] + ls[1:], "its name says"),
    (lambda ls: [ls[0], ls[1].replace("Energy Loss Price", "Loss")] + ls[2:], "missing column"),
    (lambda ls: [ls[0], ls[1] + ",LMP"] + [x + ",1" for x in ls[2:]], "repeated column"),
    (lambda ls: ls[:5] + [ls[5].rsplit(",", 1)[0]] + ls[6:], "cells where the header has"),
    (lambda ls: ls[:5] + [ls[5].replace(ls[5].split(",")[2], "n/a", 1)] + ls[6:], "not a number"),
    (lambda ls: ls[:5] + [ls[5].replace(ls[5].split(",")[2], "nan", 1)] + ls[6:], "not a finite number"),
    (lambda ls: ls[:5] + ["25" + ls[5][ls[5].index(","):]] + ls[6:], "outside 1..24"),
    (lambda ls: ls[:5] + ["," + ls[5].split(",", 1)[1]] + ls[6:], "not an integer"),
    (lambda ls: ls[:2], "no rows"),
])
def test_malformed_da_energy_files(tmp_path, mutate, match):
    with pytest.raises(ParseError, match=match):
        P.energy_lmp(write(tmp_path, DA, csv_text(mutate(lines(DA)))))


@pytest.mark.parametrize("mutate,match", [
    (lambda ls: [ls[0], ls[1].replace("Interval,", "")] + [re.sub(r"^(\d+),\d+,", r"\1,", x) for x in ls[2:]],
     "without an 'Interval' column"),
    (lambda ls: ls[:3] + [ls[3].replace("12,2,", "13,2,", 1)] + ls[4:], "file for hour 12"),
    (lambda ls: ls[:3] + [ls[3].replace("12,2,", "12,13,", 1)] + ls[4:], "outside 1..12"),
])
def test_malformed_rt_energy_files(tmp_path, mutate, match):
    with pytest.raises(ParseError, match=match):
        P.energy_lmp(write(tmp_path, RT, csv_text(mutate(lines(RT)))))


def test_unequal_interval_counts_are_an_issue(tmp_path):
    ls = lines(RT)
    drop = [i for i, x in enumerate(ls) if x.startswith("12,12,ZULU")]
    p = write(tmp_path, RT, csv_text([x for i, x in enumerate(ls) if i not in drop]))
    got = P.energy_lmp(p, strict=False)
    assert any("different interval counts" in i for i in got.issues)


def test_crlf_lf_and_bom_are_read_alike(tmp_path):
    want = P.energy_lmp(write(tmp_path, DA, FX[DA])).records
    assert P.energy_lmp(write(tmp_path, DA, FX[DA].replace("\r\n", "\n"))).records == want
    assert P.energy_lmp(write(tmp_path, DA, "﻿" + FX[DA])).records == want
    with pytest.raises(ParseError, match="not UTF-8"):
        P.energy_lmp(write(tmp_path, DA, b"\xff\xfe" + FX[DA].encode("utf-16-le")))


@pytest.mark.parametrize("name,old,new,match", [
    ("PUB_DAHourlyIntertieLMP_20261106.xml", "<DeliveryHour>5</DeliveryHour>", "<DeliveryHour>4</DeliveryHour>",
     "repeated"),
    ("PUB_DAHourlyIntertieLMP_20261106.xml", "<LMPComponent>External Congestion Price</LMPComponent>",
     "<LMPComponent>Energy Loss Price</LMPComponent>", "repeats component"),
    ("PUB_DAHourlyIntertieLMP_20261106.xml", 'docID="DAHourlyIntertieLMP"', 'docID="DATotals"', "docID"),
    ("PUB_DAHourlyIntertieLMP_20261106.xml", "<DeliveryDate>2026-11-06", "<DeliveryDate>2026-11-05", "name says"),
    ("PUB_DAConstrShadowPrices_20261101_v1.xml", "<Hour>3</Hour>\n", "", "has no <Hour>|no <Hour> before"),
    ("PUB_DAConstrShadowPrices_20261101_v1.xml", "<Hour>3</Hour>", "<Hour>2</Hour>", "repeated"),
    ("PUB_RealtimeConstrShadowPrices_20261101_v1.xml", "<ShadowPrice>0</ShadowPrice>",
     "<ShadowPrice>abc</ShadowPrice>", "not a number"),
    ("PUB_DATotals_20261106.xml", "<DeliveryHour>9</DeliveryHour>", "<DeliveryHour>8</DeliveryHour>", "repeated"),
    ("PUB_DAHourlyOntarioZonalPrice_20261106.xml", "<PricingHour>24</PricingHour>",
     "<PricingHour>25</PricingHour>", "outside 1..24"),
    ("PUB_GenOutputCapability_20261106_v24.xml", "<GeneratorName>BRAVOWF-W1</GeneratorName>",
     "<GeneratorName>ALPHAGS-G1</GeneratorName>", "repeated"),
    ("PUB_DAVirtualTransactions_20261106.xml", "<ZoneName>WEST:HUB</ZoneName>", "<ZoneName>EAST:HUB</ZoneName>",
     "repeated"),
])
def test_malformed_xml_files(tmp_path, name, old, new, match):
    assert old in FX[name]
    with pytest.raises(ParseError, match=match):
        data.adapter_for(name)(write(tmp_path, name, FX[name].replace(old, new, 1)))


@pytest.mark.parametrize("name,cut_from,cut_to,match", [
    ("PUB_DAHourlyIntertieLMP_20261106.xml", "<HourlyLMP>\n<DeliveryHour>24</DeliveryHour>", "</HourlyLMP>\n",
     "missing hour"),
    ("PUB_DAConstrShadowPrices_20261101_v1.xml", "<Hour>24</Hour>", "</ShadowPrice>\n", "not 1..24"),
    ("PUB_RealtimeConstrShadowPrices_20261101_v1.xml", "<Interval>12</Interval>", "</ShadowPrice>\n", "not 1..12"),
    ("PUB_DATotals_20261106.xml", "<HourlyEnergy>\n<DeliveryHour>24</DeliveryHour>", "</HourlyEnergy>\n",
     "missing hour"),
    ("PUB_DAIntertieSchedLimits2_20261106.xml", "<HourlyEnergy>\n<DeliveryHour>24</DeliveryHour>",
     "</HourlyEnergy>\n", "missing hour"),
])
def test_missing_hours_in_xml(tmp_path, name, cut_from, cut_to, match):
    text = FX[name]
    a = text.index(cut_from)
    b = text.index(cut_to, a) + len(cut_to)
    p = write(tmp_path, name, text[:a] + text[b:])
    adapter = data.adapter_for(name)
    with pytest.raises(ParseError, match=match):
        adapter(p)
    assert adapter(p, strict=False).issues


def test_a_file_given_to_the_wrong_adapter_is_refused(tmp_path):
    with pytest.raises(ParseError):
        P.reserve_lmp(write(tmp_path, DA, FX[DA]))
    with pytest.raises(ParseError):
        C.shadow_prices(write(tmp_path, "PUB_DATotals_20261106.xml", FX["PUB_DATotals_20261106.xml"]))
    with pytest.raises(ParseError):
        Y.totals(write(tmp_path, "PUB_DATotals_20261106.xml", FX["PUB_DAHourlyOntarioZonalPrice_20261106.xml"]))


def test_empty_and_binary_files(tmp_path):
    for name in (DA, "PUB_DATotals_20261106.xml"):
        with pytest.raises(ParseError):
            data.parse(write(tmp_path, name, b""))
        with pytest.raises(ParseError):
            data.parse(write(tmp_path, name, bytes(range(256))))
