"""A PSS/E RAW number that does not read, or is not finite, is reported, never silently replaced.

The RAW reader's number parser (importers/psse.py `_f`) returned the field's default (0.0 for a load's PL, a branch's
impedance or rating) for any token `float` refused, and let `nan` and `inf` through unchecked, with nothing in the
import report: a mistyped digit lost a load, and a `nan` rating left the branch unrated (RATE_A > 0 is false for nan),
out of N-1 monitoring. Each such field is now taken as its default (as before) and reported with its record, line and
field.
"""
from __future__ import annotations

import json
import re

import numpy as np
import pytest


@pytest.fixture(scope="module")
def raw118(tmp_path_factory) -> str:
    """IEEE 118 as PSS/E RAW (the program's own export) with branch 23-25-1 rated 178 MVA."""
    from chatlmp.agent.ops import run_op

    p = tmp_path_factory.mktemp("raw") / "case118.raw"
    run_op("cases.export", {"case": "ieee118", "to": "raw", "path": str(p),
                            "edits": [{"op": "set", "branch": "23-25-1", "rate": 178.0}]})
    return p.read_text()


def _read(text: str):
    from chatlmp.importers.psse import read_raw

    case, rep = read_raw(text.encode(), case_id="numbers")
    return case, rep.as_dict()


def _number_warnings(rep: dict) -> list[dict]:
    return [w for w in rep["warnings"] if "number" in w["message"]]


def test_the_clean_export_reads_without_a_number_warning(raw118):
    _, rep = _read(raw118)
    assert _number_warnings(rep) == []


def test_a_mistyped_load_value_is_reported(raw118):
    lines = raw118.splitlines()
    i = next(k for k, s in enumerate(lines) if "BEGIN LOAD DATA" in s.upper()) + 1
    f = lines[i].split(",")
    pl = float(f[5])
    assert pl > 0
    f[5] = " " + f"{pl:.3f}".replace(".", "O", 1)  # a letter O typed for the point
    bad = "\n".join([*lines[:i], ",".join(f), *lines[i + 1:]]) + "\n"
    clean, _ = _read(raw118)
    case, rep = _read(bad)
    assert np.isclose(clean.bus[:, 2].sum() - case.bus[:, 2].sum(), pl)  # the load is lost: it reads as its default
    w = _number_warnings(rep)
    assert len(w) == 1 and "load" in w[0]["message"], rep["warnings"]
    assert f"line {i + 1}" in json.dumps(w[0]["examples"]) and "field 6" in json.dumps(w[0]["examples"]), w


def test_a_node_breaker_number_that_does_not_read_is_reported():
    """SUBSTATION DATA (node-breaker topology: a switch's status and X, a node's bus) was read outside
    any record, so its numbers still defaulted silently. A switching device's X of `nan` and a status typed `1O`."""
    from pathlib import Path

    text = (Path(__file__).parent / "fixtures" / "psse" / "v35_node_breaker.raw").read_text()
    good = "     2,  3, '1 ','BREAKER BUS 1-2 (CLOSED)                ',     2,     1,     1, 0.00010,"
    assert good in text
    bad = text.replace(good, "     2,  3, '1 ','BREAKER BUS 1-2 (CLOSED)                ',     2,    1O,     1,     nan,")
    _, clean = _read(text)
    _, rep = _read(bad)
    assert _number_warnings(clean) == []
    w = _number_warnings(rep)
    assert w and "substation" in w[0]["message"] and w[0]["count"] == 2, rep["warnings"]
    assert "nan" in json.dumps(w) and "1O" in json.dumps(w)


@pytest.mark.parametrize("token", ["nan", "inf", "-inf"])
def test_a_non_finite_branch_rating_is_reported(raw118, token):
    pat = re.compile(r"^(\s*23\s*,\s*25\s*,\s*'1\s*'\s*,[^\n]*?,)\s*178(?:\.0+)?\s*(?=,)", re.M)
    m = pat.search(raw118)
    assert m, "the rated branch's record"
    bad = raw118[:m.start()] + m.group(1) + f" {token}" + raw118[m.end():]
    case, rep = _read(bad)
    w = _number_warnings(rep)
    assert len(w) == 1 and "branch" in w[0]["message"] and token in json.dumps(w[0]["examples"]), rep["warnings"]
    assert np.all(np.isfinite(case.branch[:, 5]))  # RATE_A: no nan reaches the case (the field reads as its default)
