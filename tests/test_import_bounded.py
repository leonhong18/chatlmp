"""What a model file can make an import do, bounded by the file itself: a few bytes of metadata must not allocate
hundreds of MB (a PyPSA network's `meta`), a record count must not send the RAW reader round in circles
(multi-terminal DC and GNE records), and a PSS/E name with a doubled apostrophe is one name."""
from __future__ import annotations

import pytest

from chatlmp.config import CASES_DIR
from chatlmp.importers.report import ImportReport

FIX = __import__("pathlib").Path(__file__).parent / "fixtures" / "psse"


# ---- PyPSA metadata arrays ------------------------------------------------------------------------------------
@pytest.mark.parametrize("value", [
    {"__nd__": "S200000000", "shape": [3], "data": ["a", "b", "c"]},  # 600 MB for three letters
    {"__nd__": "<U50000000", "shape": [2], "data": ["a", "b"]},
    {"__nd__": "V100000000", "shape": [1], "data": [0]},
    {"__nd__": "<f8", "shape": [100000, 100000], "data": [1.0]},  # a shape the data does not fill
])
def test_metadata_arrays_cannot_declare_their_own_size(value):
    import tracemalloc

    from chatlmp.pypsa_model.meta import decode

    tracemalloc.start()
    try:
        try:
            a = decode(value)
        except ValueError:
            a = None
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 10 * 2**20, peak
    if a is not None:  # a string array decodes at the width its data needs
        assert a.nbytes <= 64
        assert [x.decode() if isinstance(x, bytes) else x for x in a.tolist()] == value["data"]


def test_a_metadata_column_cannot_declare_its_own_width():
    """The per-element columns (`n.meta["gs"]["columns"]`, `meta.from_column`) took their dtype from
    the file too, so the same S200000000 spec on a Bus column allocated 200 MB per bus on every load."""
    import tracemalloc

    from chatlmp.pypsa_model.meta import from_column

    tracemalloc.start()
    try:
        a = from_column(["a", "b", "c"], {"key": "x", "nd": "S200000000"})
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 10 * 2**20 and a.nbytes <= 64, peak
    assert from_column([1.5, 2.0], {"key": "x", "nd": "<f8"}).dtype == "float64"


def test_metadata_arrays_of_real_dtypes_still_decode():
    import numpy as np

    from chatlmp.pypsa_model.meta import decode, encode

    for a in (np.arange(6, dtype=np.int64).reshape(2, 3), np.array([1.5, np.nan]), np.array([True, False]),
              np.array(["bus 1", "a"]), np.array([1 + 2j])):
        b = decode(encode(a))
        assert b.dtype == a.dtype and b.shape == a.shape
        assert np.array_equal(a, b, equal_nan=a.dtype.kind == "f")


# ---- RAW record counts --------------------------------------------------------------------------------------
def _with(tmp_path, after: str, line: str):
    text = (FIX / "v34_ratings.raw").read_text()
    i = text.index(after)
    i = text.index("\n", i) + 1
    p = tmp_path / "counts.raw"
    p.write_text(text[:i] + line + "\n" + text[i:])
    return p


@pytest.mark.parametrize("after, line", [
    ("BEGIN MULTI-TERMINAL DC DATA", "'A', -1, 0, 0"),
    ("BEGIN GNE DEVICE DATA", "'G', 'MODEL', 0, -30, 0, 0, 1, 1, 0"),
], ids=["mtdc", "gne"])
def test_a_negative_record_count_is_reported_not_looped_on(tmp_path, monkeypatch, after, line):
    from chatlmp.importers.psse import read_raw

    calls = {"n": 0}
    real = ImportReport.count

    def count(self, *a, **k):  # each turn of the loop counts a record: a runaway loop stops here, not in swap
        calls["n"] += 1
        if calls["n"] > 100000:
            raise RuntimeError("the record loop does not advance")
        return real(self, *a, **k)

    monkeypatch.setattr(ImportReport, "count", count)
    case, rep = read_raw(_with(tmp_path, after, line))
    assert case.nb > 0
    msgs = [w["message"] for w in rep.as_dict()["warnings"]]
    assert any("count" in m and "negative" in m for m in msgs), msgs


# ---- a doubled apostrophe inside a quoted name ---------------------------------------------------------------
def test_a_doubled_apostrophe_is_one_apostrophe_of_one_name():
    from chatlmp.importers.psse import tokenize

    toks, _ = tokenize("    1,'1'' DROP    ', 240.0000,3,   1")
    assert toks == ["1", "1' DROP    ", "240.0000", "3", "1"]
    assert tokenize("'',0,0.0")[0] == ["", "0", "0.0"]  # an empty name is still empty
    assert tokenize("1,'O'Donnell 115', 115.0")[0] == ["1", "O'Donnell 115", "115.0"]  # PowerWorld's unescaped one
    assert tokenize("1,'IT''S', 2")[0] == ["1", "IT'S", "2"]


def test_a_powermodels_file_with_a_doubled_apostrophe_reads_its_bus():
    """PowerModels' case3.raw names bus 1 '1'' DROP': the name was split at the doubled quote, so bus 1 read with base
    kV 0 and a default type, and the number warnings of the first fix stage reported it."""
    from chatlmp.importers.psse import read_raw
    from chatlmp.model.case import BASE_KV, BUS_TYPE

    p = CASES_DIR / "psse-tests" / "powermodels" / "pti" / "case3.raw"
    if not p.is_file():
        pytest.skip("case3.raw missing (scripts/fetch_test_models.py)")
    case, rep = read_raw(p)
    i = case.bus_index(1)
    assert case.bus_names[i].strip() == "1' DROP"
    assert case.bus[i, BASE_KV] == 240.0 and case.bus[i, BUS_TYPE] == 3
    assert not [w for w in rep.as_dict()["warnings"] if "raw-number" in str(w)], rep.as_dict()["warnings"]
