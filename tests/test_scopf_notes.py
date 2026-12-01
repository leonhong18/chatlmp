"""A certified SCOPF says what `certified` does not: pairs left on penalty slack (λ and the LMPs then carry penalty
prices) and an empty monitored set (a plain OPF). The CLI/MCP op and the API carry the same `notes`, worded once in
`engine/scopf.py` `result_notes`."""
import time

from fastapi.testclient import TestClient

from chatlmp.agent.ops import run_op
from chatlmp.api.app import app

TIGHT = [f"branch_rating branch={k} mva=5" for k in (6, 7, 8)]  # three rated IEEE 118 branches no dispatch can meet


def _penalty_note(notes, n):
    hits = [x for x in notes or [] if x.startswith(f"{n} pairs on penalty slack: LMPs carry penalty prices.")]
    assert len(hits) == 1, notes
    return hits[0]


def test_op_says_an_unrated_case_monitors_nothing(ieee118):
    out = run_op("scopf", {"case": "ieee118", "limit": 1})
    assert out["certified"] and out["summary"]["counts"]["monitored"] == 0
    assert [x for x in out["notes"] if x.startswith("Nothing monitored: this equals a plain OPF.")], out.get("notes")


def test_op_says_penalty_slack_sets_the_prices(ieee118):
    out = run_op("scopf", {"case": "ieee118", "edits": TIGHT, "limit": 1})
    n = out["summary"]["unenforced_pairs"]
    assert out["certified"] and n > 0
    note = _penalty_note(out.get("notes"), n)
    assert "certified" in note and "$1,000,000/MWh" in note  # the Att. P 345 kV contingency penalty
    clean = run_op("scopf", {"case": "ieee118", "edits": ["branch_rating branch=6 mva=200"], "limit": 1})
    assert clean["summary"]["unenforced_pairs"] == 0 and "notes" not in clean  # nothing to warn about


def test_op_suggests_monitoring_higher_voltages(texas):
    """Texas2k is not N-1 secure below 345 kV: monitoring every voltage leaves lower-voltage pairs on penalty."""
    out = run_op("scopf", {"case": "texas2k", "limit": 1})
    note = _penalty_note(out.get("notes"), out["summary"]["unenforced_pairs"])
    assert out["certified"] and "--monitor-min-kv 345" in note


def test_api_carries_the_same_notes(ieee118):
    with TestClient(app, base_url="http://127.0.0.1") as c:
        sid = c.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
        r = c.post(f"/api/sessions/{sid}/scopf", json={"limit": 1}).json()
        assert r["scopf"]["certified"] and r["scopf"]["counts"]["monitored"] == 0
        assert r["notes"] == r["scopf"]["notes"] and r["notes"][0].startswith("Nothing monitored")
        for k in (6, 7, 8):
            assert c.post(f"/api/sessions/{sid}/edit?solve=none",
                          json={"op": "branch_rating", "branch": k, "mva": 5}).status_code == 200
        r = c.post(f"/api/sessions/{sid}/scopf", json={"limit": 1}).json()
        sc = r["scopf"]
        assert sc["certified"] and sc["unenforced_pairs"] > 0
        assert r["notes"] == sc["notes"]
        _penalty_note(sc["notes"], sc["unenforced_pairs"])
        agent = run_op("scopf", {"case": "ieee118", "edits": TIGHT, "limit": 1})
        assert agent["notes"] == sc["notes"]  # one wording for the API, the CLI and the MCP tool
        c.post(f"/api/sessions/{sid}/scopf/jobs", json={"limit": 1})
        for _ in range(400):
            j = c.get(f"/api/sessions/{sid}/scopf/jobs/current?limit=1").json()
            if j["job"]["state"] != "running":
                break
            time.sleep(0.05)
        assert j["job"]["state"] == "done" and j["result"]["notes"] == sc["notes"]


def test_compare_keeps_each_sides_notes(ieee118):
    out = run_op("compare", {"other": "ieee118", "command": "scopf", "limit": 1})
    for side in ("base", "other"):
        assert out[side]["certified"] and out[side]["notes"][0].startswith("Nothing monitored"), out[side]


def test_notes_count_every_pair_not_the_shown_ones(ieee118):
    """`limit` trims the pairs shown, never the count the note is written from."""
    a = run_op("scopf", {"case": "ieee118", "edits": TIGHT, "limit": 1})
    b = run_op("scopf", {"case": "ieee118", "edits": TIGHT, "limit": 50})
    assert a["notes"] == b["notes"] and len(a["pairs"]) == 1
