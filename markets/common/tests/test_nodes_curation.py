"""The generic curation store and queue: one data root per market, decisions journalled and undoable."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from chatlmp_markets.nodes import curation as C
from chatlmp_markets.nodes.matcher import Placement


def test_each_market_has_its_own_data_root(monkeypatch, tmp_path):
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "data"))
    monkeypatch.delenv(C.CURATION_ENV, raising=False)
    assert C.curation_root("pjm") == tmp_path / "data" / "pjm" / "curation"
    assert C.curation_root("miso") != C.curation_root("pjm")
    # never inside the release folder `<data>/markets/<m>`, which `markets fetch` replaces whole
    assert C.market_root("pjm") == tmp_path / "data" / "markets" / "pjm"
    assert C.market_root("pjm") not in C.curation_root("pjm").parents
    assert C.own_root("pjm") == tmp_path / "data" / "pjm"
    monkeypatch.setenv(C.CURATION_ENV, str(tmp_path / "cur"))
    assert C.curation_root("spp") == tmp_path / "cur" / "spp"
    with pytest.raises(ValueError):
        C.curation_root("../other")
    a, b = C.CurationStore.for_market("pjm"), C.CurationStore.for_market("nyiso")
    a.decide([{"target": "ALPHA", "action": "place", "lon": -80.0, "lat": 40.0}], actor=C.OWNER)
    assert "ALPHA" in a.decisions() and b.decisions() == {}
    # nothing lands in a curation folder shared by every market at the data root
    assert not any(Path(tmp_path / "data").glob("curation/*"))


def test_decide_reject_bars_and_effective(tmp_path):
    s = C.CurationStore(tmp_path / "m", bbox=(-100.0, 30.0, -70.0, 50.0))
    s.decide([{"target": "A", "action": "match", "site": 42, "lon": -80.0, "lat": 40.0, "site_name": "Alpha"},
              {"target": "B", "action": "reject", "prior": {"method": "match-graph", "site": 7, "lon": -81.0, "lat": 41.0}},
              {"target": "C", "action": "not-in-source", "lon": -82.0, "lat": 42.0, "note": "=SUM(A1)"},
              {"target": "A", "action": "area", "area": "PJM"}], actor="owner")
    d = s.decisions()
    assert set(d) == {"A", "B", "C", "A#area"} and d["A"]["site"] == 42 and d["A"]["provenance"] == "owner-curated"
    assert d["C"]["note"] == "=SUM(A1)"  # a formula is written quoted and read back as typed
    assert "'=SUM" in (s.root / "decisions.csv").read_text()
    placed, barred, held, areas = C.effective(d)
    assert set(placed) == {"A", "C"} and placed["A"].method == "curated" and placed["A"].site == 42
    assert barred == {"B": [(7, -81.0, 41.0)]} and held == {"B"} and areas == {"A": "PJM"}
    # rejected again while unplaced: the earlier bar stands
    s.decide([{"target": "B", "action": "reject"}], actor="agent-7")
    assert s.decisions()["B"]["prior_site"] == 7 and s.decisions()["B"]["provenance"] == "agent-curated"
    for bad in ({"target": "X", "action": "match", "lon": -80.0, "lat": 40.0}, {"target": "X", "action": "place"},
                {"target": "X", "action": "area"}, {"target": "X", "action": "nope"},
                {"target": "X", "action": "place", "lon": 10.0, "lat": 10.0}):
        with pytest.raises(ValueError):
            s.decide([bad], actor=C.OWNER)


def test_undo_restores_and_keeps_newer_rows(tmp_path):
    s = C.CurationStore(tmp_path / "m")
    s.decide([{"target": "A", "action": "place", "lon": -80.0, "lat": 40.0}], actor="owner")
    s.decide([{"target": "A", "action": "place", "lon": -80.5, "lat": 40.5}, {"target": "B", "action": "place", "lon": -81.0,
                                                                              "lat": 41.0}], actor="agent-1")
    s.decide([{"target": "B", "action": "place", "lon": -82.0, "lat": 42.0}], actor="owner")
    u = s.undo(actor="agent-1")  # A goes back; B changed since, so it is kept
    assert u["targets"] == ["A"] and u["kept"] == ["B"]
    assert s.decisions()["A"]["lon"] == -80.0 and s.decisions()["B"]["lon"] == -82.0
    with pytest.raises(KeyError):
        s.undo(actor="nobody")
    s.clear(["A"], actor=C.OWNER)
    assert "A" not in s.decisions()
    assert [e["op"] for e in s.journal()] == ["decide", "decide", "decide", "undo", "clear"]


def test_an_unfinished_journal_line_is_dropped_and_corruption_refused(tmp_path):
    s = C.CurationStore(tmp_path / "m")
    s.decide([{"target": "A", "action": "place", "lon": -80.0, "lat": 40.0}], actor=C.OWNER)
    with open(s.root / "journal.jsonl", "a") as f:
        f.write('{"id": 2, "op": "dec')
    s.decide([{"target": "B", "action": "place", "lon": -80.0, "lat": 40.0}], actor=C.OWNER)
    assert [e["id"] for e in s.journal()] == [1, 2]
    (s.root / "journal.jsonl").write_text("garbage\n" + (s.root / "journal.jsonl").read_text())
    with pytest.raises(RuntimeError, match="not a journal entry"):
        s.journal()


def test_export_and_import(tmp_path):
    a = C.CurationStore(tmp_path / "a")
    a.decide([{"target": "A", "action": "place", "lon": -80.0, "lat": 40.0}], actor="owner")
    a.decide([{"target": "B", "action": "area", "area": "MISO"}], actor="agent-2")
    doc = json.loads(json.dumps(a.export()))
    b = C.CurationStore(tmp_path / "b")
    b.decide([{"target": "Z", "action": "place", "lon": -81.0, "lat": 41.0}], actor=C.OWNER)
    got = b.import_(doc, actor="owner", owner_rows=True)  # the owner vouches for the file's owner rows
    assert got["added"] == 2 and set(b.decisions()) == {"A", "B#area", "Z"}
    assert b.decisions()["A"]["provenance"] == "owner-curated" and b.decisions()["B#area"]["provenance"] == "agent-curated"
    assert b.import_(doc, actor="owner", owner_rows=True)["unchanged"] == 2
    c = C.CurationStore(tmp_path / "c")
    c.import_(doc, actor="agent-9")
    assert {r["provenance"] for r in c.decisions().values()} == {"agent-curated"}  # the importer's, not the file's
    assert b.import_(doc, actor=C.OWNER, mode="replace", owner_rows=True)["removed"] == 1 and "Z" not in b.decisions()
    with pytest.raises(ValueError):
        b.import_({"format": "something else"}, actor=C.OWNER)


def test_the_queue_orders_open_targets_and_shows_suggestions(tmp_path):
    s = C.CurationStore(tmp_path / "m")
    placements = {"A": Placement("A", 1, -80.0, 40.0, "match-graph", "high"),
                  "B": Placement("B", 2, -80.0, 40.0, "alias", "low"),
                  "D": Placement("D", 4, -80.0, 40.0, "curated", "curated", review="owner-curated")}
    sug = {"C": [{"site": 9, "site_name": "Cedar", "lon": -80.1, "lat": 40.1, "p": 0.9, "grade": "medium", "classes": "name"}]}
    s.decide([{"target": "D", "action": "place", "lon": -80.0, "lat": 40.0}], actor=C.OWNER)
    s.defer("E", actor=C.OWNER)
    q = C.queue(s, ["A", "B", "C", "D", "E", "F"], placements, sug, priority={"C": 5.0, "F": 9.0, "E": 99.0})
    assert [i["target"] for i in q["items"]] == ["F", "C", "B", "E"]  # skipped last; then by priority
    assert q["items"][1]["suggestion"]["site"] == 9 and q["items"][2]["reason"] == "low-confidence"
    assert q["counts"] == {"open": 4, "deferred": 1, "decided": 1, "all": 5}
    assert [i["target"] for i in C.queue(s, list("ABCDEF"), placements, status="decided")["items"]] == ["D"]
    assert [i["target"] for i in C.queue(s, list("ABCDEF"), placements, status="deferred")["items"]] == ["E"]
    s.decide([{"target": "E", "action": "reject"}], actor=C.OWNER)
    assert "E" not in s.deferred()  # a decided target is no longer skipped
    assert C.orphans(s.decisions(), ["A", "D"]) == ["E"]
    assert math.isnan(C.effective(s.decisions())[1]["E"][0][1])
