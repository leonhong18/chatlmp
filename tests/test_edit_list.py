"""The edit list (docs/flexibility.md, "The edit list"): what each edit changed, removing one and putting it back, the
inspectors' element values, and the CLI command and MCP call that run the same scenario as the studio shows it."""
import json
import shlex

import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp import brand, edit_list, session as session_mod
from chatlmp.agent.cli import main
from chatlmp.agent.target import EDIT_RECIPES, parse_edit
from chatlmp.api.app import app
from chatlmp.model.case import PMAX, RATE_A
from chatlmp.pypsa_model.refs import positional_op
from chatlmp.session import Session

pytestmark = pytest.mark.cases("texas2k")


@pytest.fixture(scope="module")
def client():
    return TestClient(app, base_url="http://127.0.0.1")


def _345(s: Session) -> int:
    """The most loaded 345 kV line in a DC solve: a derate of it moves the solution."""
    r = s.solve("dc")["dc"]
    kv = s.case.branch_kv()
    rated = (s.case.branch[:, RATE_A] > 0) & (kv >= 345) & np.array([k == "line" for k in s.case.branch_kind])
    return int(np.nanargmax(np.where(rated, np.nan_to_num(r.loading), -1)))


def test_each_edit_says_what_it_changed_from_and_to():
    s = Session("texas2k")
    k = _345(s)
    rate = float(s.case.branch[k, RATE_A])
    g = int(np.flatnonzero(s.state.gen_on & (s.case.gen[:, PMAX] > 100))[0])
    pmax = float(s.case.gen[g, PMAX])
    for op in ({"op": "set", "branch": k, "rate": round(0.8 * rate, 1)}, {"op": "branch_status", "branch": k, "on": False},
               {"op": "set", "gen": g, "pmax": round(0.8 * pmax, 1)}, {"op": "gen_status", "gen": g, "on": False},
               {"op": "set", "load": "L2", "pd": 275.0}, {"op": "load_scale", "bus": 3, "factor": 1.1},
               {"op": "renewables", "fraction": 0.5}):
        s.apply(positional_op(s.view, op))
    e = s.history_view()["undo"]
    assert len(e) == 7
    assert e[0]["target"] == {"kind": "branch", "key": str(s.view.branch_names[k]), "row": k,
                              "name": e[0]["plain"].split(":")[0]}
    before, after, base = e[0]["values"]["rate"]
    assert before == base == pytest.approx(rate) and after == round(0.8 * rate, 1)
    assert ": rating " in e[0]["plain"] and e[0]["plain"].endswith("MVA (80%)") and "→" in e[0]["plain"]
    assert e[1]["plain"].endswith(": out of service") and e[1]["values"]["on"] == [True, False, True]
    assert e[2]["target"]["kind"] == "gen" and "capacity" in e[2]["plain"] and e[2]["plain"].endswith("MW (80%)")
    assert e[3]["plain"].endswith(": off")
    assert {k: e[4]["target"][k] for k in ("kind", "key", "row")} == {"kind": "load", "key": "L2", "row": 0}
    assert e[4]["plain"].startswith("Load L2 at ")
    assert e[5]["target"]["kind"] == "bus" and e[5]["values"]["factor"] == [1.0, 1.1, 1.0]
    assert "target" not in e[6] and "values" not in e[6]  # a scenario knob: the session's own label
    assert s.history_view()["logged"] == 0


def test_removing_an_edit_replays_the_rest_exactly_and_putting_it_back_restores_it():
    s = Session("texas2k")
    k = _345(s)
    ops = [positional_op(s.view, op) for op in (
        {"op": "set", "branch": k, "rate": 500.0}, {"op": "set", "gen": 5, "pmax": 300.0},
        {"op": "branch_status", "branch": 10, "on": False}, {"op": "set", "branch": k, "x_scale": 1.3})]
    for op in ops:
        s.apply(op)
    full = s.solve("dc")["dc"].pf.copy()
    s.undo()
    assert s.future  # a redo waits; a rewrite drops it, as any edit does
    s.redo()
    off, new = s.rewrite(ops[:1] + ops[2:])
    assert [e.op for e in off] == ops[:0:-1] and [e.op for e in new] == ops[2:] and not s.future
    fresh = Session("texas2k")
    for op in ops[:1] + ops[2:]:
        fresh.apply(op)
    assert s.edit_ops() == fresh.edit_ops()
    assert np.array_equal(s.solve("dc")["dc"].pf, fresh.solve("dc")["dc"].pf)
    assert np.array_equal(s.state.pmax, fresh.state.pmax)
    s.rewrite(ops)  # put back where it was: the original scenario, flow for flow
    assert np.array_equal(s.solve("dc")["dc"].pf, full)


def test_a_rewrite_is_all_or_nothing():
    s = Session("texas2k")
    ops = [positional_op(s.view, op) for op in ({"op": "set", "branch": 3, "rate": 50.0}, {"op": "gen_status", "gen": 4, "on": False},
                                                {"op": "set", "gen": 7, "pmax": 200.0})]
    for op in ops:
        s.apply(op)
    s.undo()  # a redo in waiting stays through a rewrite that fails
    net_before, state_before, ops_before = s.net.lines.copy(), s.state.copy(), s.edit_ops()
    with pytest.raises(Exception):
        s.rewrite(ops[1:2] + [{"op": "set", "gen": "no-such-unit", "pmax": 1.0}])
    assert s.edit_ops() == ops_before and len(s.future) == 1 and s.future[0].op == ops[2]
    assert s.net.lines.equals(net_before)
    assert np.array_equal(s.state.gen_on, state_before.gen_on) and np.array_equal(s.state.pmax, state_before.pmax)


def test_past_the_undo_history_its_edits_still_change_and_the_older_ones_stay(monkeypatch):
    monkeypatch.setattr(session_mod, "HISTORY_LIMIT", 3)
    s = Session("texas2k")
    ops = [positional_op(s.view, {"op": "gen_p", "gen": g, "mw": 50.0}) for g in range(5)]
    for op in ops:
        s.apply(op)
    h = s.history_view()
    assert h["logged"] == 2 and [e["op"] for e in h["undo"]] == ops[2:]
    s.rewrite(ops[2:3] + ops[4:])  # the list's ops are the undo history's: the middle one goes
    assert s.edit_ops() == ops[:3] + ops[4:]
    s.rewrite(ops[2:])  # put back, past the limit while it applies: the history is trimmed once it stands
    assert s.edit_ops() == ops and len(s.history) == 3 and s.history_view()["logged"] == 2
    with pytest.raises(Exception):
        s.rewrite([{"op": "gen_p", "gen": "no-such-unit", "mw": 1.0}] + ops[2:])
    assert s.edit_ops() == ops and len(s.history) == 3


def test_a_list_equal_to_the_history_changes_nothing():
    s = Session("texas2k")
    ops = [positional_op(s.view, {"op": "gen_status", "gen": 4, "on": False}), {"op": "set", "load": "L2", "pd": 200.0}]
    for op in ops:
        s.apply(op)
    s.undo()
    version = s.version
    assert s.rewrite(ops[:1]) == ([], []) and s.version == version and len(s.future) == 1  # the redo stays


def test_a_label_names_an_element_a_later_edit_removed_and_holds_a_picks_share():
    s = Session("texas2k")
    k = int(np.flatnonzero((s.case.branch[:, RATE_A] > 5) & (s.case.branch[:, RATE_A] < 10))[0])
    rate = float(s.case.branch[k, RATE_A])
    s.apply(positional_op(s.view, {"op": "set", "branch": k, "rate": round(0.8 * rate, 2)}))  # as a pick sends it
    name = str(s.view.branch_names[k])
    plain = s.history_view()["undo"][0]["plain"]
    assert plain.endswith("MVA (80%)"), plain
    s.apply({"op": "remove", "branch": name})
    h = s.history_view()["undo"]
    assert h[0]["target"]["row"] == -1 and h[0]["plain"] == plain  # the name it had, not its key
    assert h[1]["plain"] == h[1]["label"] and h[1]["label"].startswith("Remove ")


def test_the_recipes_are_the_80_percent_derates_they_say_and_apply():
    s = Session("texas2k")
    by = {r["task"].split(" (")[0]: parse_edit(r["edit"]) for r in EDIT_RECIPES}
    line = by["derate a line to 80%"]
    assert line["rate"] == pytest.approx(0.8 * s.case.branch[line["branch"], RATE_A], abs=0.05)
    unit = by["derate a unit to 80% of its capacity"]
    assert unit["pmax"] == pytest.approx(0.8 * s.case.gen[unit["gen"], PMAX], abs=0.05)
    for r in EDIT_RECIPES:
        s.apply(parse_edit(r["edit"]))


# ---- the API ------------------------------------------------------------------------------------------------------
def _session(client, mode="dc") -> str:
    return client.post("/api/sessions", json={"case": "texas2k", "mode": mode}).json()["network"]["session"]


A, B, C = {"op": "set", "branch": 3, "rate": 50.0}, {"op": "gen_status", "gen": 4, "on": False}, {"op": "set", "gen": 7, "pmax": 200.0}


def _history(client, sid) -> dict:
    return client.get(f"/api/sessions/{sid}/state").json()["history"]


def _ops(client, sid) -> list:
    return [e["op"] for e in _history(client, sid)["undo"]]


def test_put_edits_removes_one_and_puts_it_back(client):
    sid = _session(client)
    for op in (A, B, C):
        assert client.post(f"/api/sessions/{sid}/edit", json=op).status_code == 200
    h = _history(client, sid)
    ops = [e["op"] for e in h["undo"]]
    r = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[:1] + ops[2:], "version": h["version"]})
    assert r.status_code == 200, r.text
    p = r.json()
    assert [e["op"] for e in p["history"]["undo"]] == ops[:1] + ops[2:]
    assert p["state"]["gen_on"][4] == 1 and p["result"]["mode"] == "dc"
    assert p["structure"]["added"] == {} and p["structure"]["removed"] == {}
    back = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops, "version": p["history"]["version"]}).json()
    assert [e["op"] for e in back["history"]["undo"]] == ops and back["state"]["gen_on"][4] == 0
    bad = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops + [{"op": "set", "gen": "nope", "pmax": 1}],
                                                         "version": back["history"]["version"]})
    assert bad.status_code == 404 and _ops(client, sid) == ops


def test_two_removals_read_from_one_list_take_off_only_the_first(client):
    """Two quick clicks on × compute both lists from the history on screen: the second one names a version the first
    has moved on from, so it changes nothing (409); B is not brought back and C stays."""
    sid = _session(client)
    for op in (A, B, C):
        client.post(f"/api/sessions/{sid}/edit", json=op)
    h = _history(client, sid)
    ops = [e["op"] for e in h["undo"]]
    first = client.put(f"/api/sessions/{sid}/edits", json={"edits": [ops[0], ops[2]], "version": h["version"]})
    second = client.put(f"/api/sessions/{sid}/edits", json={"edits": [ops[0], ops[1]], "version": h["version"]})
    assert first.status_code == 200 and second.status_code == 409, second.text
    assert _ops(client, sid) == [ops[0], ops[2]]


def test_a_removal_read_before_an_edit_landed_changes_nothing(client):
    """An inspector edit lands, then a × computed from the list before its reply: 409, and the new edit stays."""
    sid = _session(client)
    for op in (A, B, C):
        client.post(f"/api/sessions/{sid}/edit", json=op)
    h = _history(client, sid)
    ops = [e["op"] for e in h["undo"]]
    assert client.post(f"/api/sessions/{sid}/edit", json={"op": "set", "gen": 9, "pmax": 150.0}).status_code == 200
    stale = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[1:], "version": h["version"]})
    assert stale.status_code == 409 and "changed" in stale.json()["detail"]
    after = _ops(client, sid)
    assert after[:3] == ops and len(after) == 4 and after[3]["op"] == "set" and after[3]["pmax"] == 150.0


def test_a_put_that_changes_nothing_keeps_the_redo_and_tells_no_one(client, monkeypatch):
    import chatlmp.api.app as api_app

    told = []
    monkeypatch.setattr(api_app, "_edited", lambda s, label: told.append(label))  # the sockets' broadcast
    sid = _session(client)
    for op in (A, B):
        client.post(f"/api/sessions/{sid}/edit", json=op)
    client.post(f"/api/sessions/{sid}/undo")
    h, told[:] = _history(client, sid), []
    r = client.put(f"/api/sessions/{sid}/edits", json={"edits": [e["op"] for e in h["undo"]], "version": h["version"]})
    assert r.status_code == 200 and r.json()["edit"] is None and told == []
    assert r.json()["history"]["version"] == h["version"] and len(r.json()["history"]["redo"]) == 1


def test_put_edits_reports_an_add_taken_off(client):
    sid = _session(client)
    add = {"op": "add_load", "name": "dc-1", "bus": 1857, "pd": 120}
    assert client.post(f"/api/sessions/{sid}/edit", json=add).status_code == 200
    p = client.put(f"/api/sessions/{sid}/edits", json={"edits": [], "version": _history(client, sid)["version"]}).json()
    assert p["structure"]["removed"] == {"load": ["dc-1"]} and p["history"]["undo"] == []


def _new_station(client, sid: str, net: dict, kv: float, name: str) -> tuple[dict, dict]:
    """A bus `name` at `kv` beside the first bus of that voltage, and a line from it to that bus (two edits)."""
    b = net["buses"]["kv"].index(kv)
    new = max(net["buses"]["id"]) + 1
    bus = {"op": "add_bus", "name": name, "number": new, "kv": kv, "lon": net["buses"]["lon"][b] + 0.3,
           "lat": net["buses"]["lat"][b] + 0.2}
    line = {"op": "add_branch", "name": f"{name} tie", "from": new, "to": net["buses"]["id"][b], "kind": "line",
            "x": 0.01, "rate": 500.0}
    for op in (bus, line):
        assert client.post(f"/api/sessions/{sid}/edit", json=op).status_code == 200
    return bus, line


def test_after_a_refused_rewrite_the_list_read_again_rewrites(client):
    """Taking off an add that a later edit uses is refused and changes no edit, but its undo and redo move the history's
    version: the list read at the old version is now a 409, so the studio reads the history again after a refusal, and
    a rewrite at the version it reads succeeds."""
    created = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()
    sid = created["network"]["session"]
    _new_station(client, sid, created["network"], 345.0, "RV 345")
    h = _history(client, sid)
    ops = [e["op"] for e in h["undo"]]
    refused = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[1:], "version": h["version"]})
    assert refused.status_code in (400, 404)
    again = _history(client, sid)
    assert [e["op"] for e in again["undo"]] == ops
    if again["version"] != h["version"]:
        stale = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[:1], "version": h["version"]})
        assert stale.status_code == 409
    r = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[:1], "version": again["version"]})
    assert r.status_code == 200, r.text
    assert r.json()["structure"]["removed"] == {"branch": ["RV 345 tie"]}


def test_taking_an_add_off_the_list_says_what_it_islands(client):
    """The edit list's rewrite reports the loaded buses it cuts off, as the edit that cuts them does: a load at a new
    115 kV bus, then the line that fed it taken off the list."""
    created = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()
    sid = created["network"]["session"]
    bus, _ = _new_station(client, sid, created["network"], 115.0, "RV isl 115")
    load = {"op": "add_load", "name": "RV load", "bus": bus["number"], "pd": 48.0}
    assert client.post(f"/api/sessions/{sid}/edit", json=load).json()["structure"]["islanded"] is None
    h = _history(client, sid)
    ops = [e["op"] for e in h["undo"]]
    r = client.put(f"/api/sessions/{sid}/edits", json={"edits": [ops[0], ops[2]], "version": h["version"]})
    assert r.status_code == 200, r.text
    assert r.json()["structure"]["islanded"] == {"buses": ["RV isl 115"], "load_mw": 48.0}
    back = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops, "version": r.json()["history"]["version"]})
    assert back.json()["structure"]["islanded"] is None


def test_the_load_weighted_lmp_prices_only_the_load_served(client):
    """Load an edit cuts off is unserved, not bought at $0: with a new station's 1,500 MW load islanded (its line
    removed), the OPF's load-weighted LMP (the Build tool's before/after price) is the price the served load pays, the
    same as with that load removed instead."""
    prices = []
    for cut in ("line", "load"):
        created = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()
        sid = created["network"]["session"]
        bus, line = _new_station(client, sid, created["network"], 345.0, "LW 345")
        load = {"op": "add_load", "name": "LW load", "bus": bus["number"], "pd": 1500.0}
        assert client.post(f"/api/sessions/{sid}/edit", json=load).status_code == 200
        op = {"op": "remove", "branch": line["name"]} if cut == "line" else {"op": "remove", "load": "LW load"}
        r = client.post(f"/api/sessions/{sid}/edit", json=op).json()
        if cut == "line":
            assert r["structure"]["islanded"] == {"buses": ["LW 345"], "load_mw": 1500.0}
        prices.append(client.post(f"/api/sessions/{sid}/opf", json={}).json()["summary"]["lmp_load_weighted"])
    assert prices[0] == pytest.approx(prices[1], abs=0.011), prices


def test_an_edit_reply_patches_the_payload_columns_it_changed(client):
    """A derate's reply carries the payload's new rating (so the Outage list and the Δ-flow scale follow it without a
    re-fetch), its undo the old one; a reset carries none (the client re-fetches)."""
    created = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()
    sid, net = created["network"]["session"], created["network"]
    p = client.post(f"/api/sessions/{sid}/edit", json={"op": "set", "branch": 3, "rate": 50.0}).json()
    assert p["patch"]["from"] == net["network_version"] and p["patch"]["to"] == p["network_version"]
    assert p["patch"]["branch"]["rows"] == [3] and p["patch"]["branch"]["rate"] == [50.0]
    q = client.post(f"/api/sessions/{sid}/edit", json={"op": "set", "load": "L2", "pd": 120.0, "qd": 30.0}).json()
    assert q["patch"]["load"] == {"rows": [0], "p": [120.0], "q": [30.0]} and q["patch"]["bus"]["pd"] == [120.0]
    u = client.post(f"/api/sessions/{sid}/undo").json()
    assert u["patch"]["load"]["p"] == [net["loads"]["p"][0]]
    assert "patch" not in client.post(f"/api/sessions/{sid}/edit", json={"op": "gen_status", "gen": 4, "on": False}).json()
    assert client.post(f"/api/sessions/{sid}/edit", json={"op": "reset"}).json()["patch"] is None


def test_elements_now_and_in_the_case(client):
    sid = _session(client)
    client.post(f"/api/sessions/{sid}/edit", json={"op": "set", "branch": 3, "rate": 50.0})
    client.post(f"/api/sessions/{sid}/edit", json={"op": "set", "gen": 7, "pmax": 200.0, "cost": 31.5})
    e = client.get(f"/api/sessions/{sid}/elements?branch=3&gen=7&bus=1,2").json()
    b, g = e["branch"][0], e["gen"][0]
    assert b["row"] == 3 and b["values"]["rate"]["now"] == 50.0 and b["values"]["rate"]["base"] != 50.0
    assert set(b["values"]) == set(edit_list.BRANCH_ATTRS)
    assert g["values"]["pmax"] == {"now": 200.0, "base": g["values"]["pmax"]["base"]} and g["values"]["cost"]["now"] == 31.5
    assert g["cost_editable"] is True  # Texas2k's default (studio) costs read the network's own cost columns
    loads = [ld for bus in e["bus"] for ld in bus["loads"]]
    assert loads and all(set(ld["values"]) == {"pd", "qd"} for ld in loads)
    assert client.get(f"/api/sessions/{sid}/elements?branch=999999").status_code == 404
    assert client.get(f"/api/sessions/{sid}/elements?gen=x").status_code == 400


def _cli(capsys, line: str) -> dict:
    words = shlex.split(line)
    assert words[0] == brand.COMMAND
    capsys.readouterr()
    assert main(words[1:]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("mode", ["dc", "ac"])
def test_copy_as_cli_reproduces_what_the_studio_shows(client, capsys, mode):
    """The acceptance case: a line derated to 80%, a unit derated and another taken off in the studio; the copied
    command, run as typed, gives the studio's max loading and the OPF's lambda (and the AC solution's losses)."""
    sid = _session(client, mode)
    s = Session("texas2k")
    k = _345(s)
    on = np.flatnonzero(s.state.gen_on & (s.case.gen[:, PMAX] > 200))
    g1, g2 = int(on[0]), int(on[1])
    rate, pmax = float(s.case.branch[k, RATE_A]), float(s.case.gen[g1, PMAX])
    for op in ({"op": "set", "branch": k, "rate": round(0.8 * rate, 1)}, {"op": "set", "gen": g1, "pmax": round(0.8 * pmax, 1)},
               {"op": "gen_status", "gen": g2, "on": False}):
        r = client.post(f"/api/sessions/{sid}/edit", json=op)
        assert r.status_code == 200, r.text
    ui = r.json()["result"]
    assert ui["converged"] and ui["mode"] == mode
    rep = client.post(f"/api/sessions/{sid}/reproduce", json={"command": mode}).json()
    assert rep["cli"].startswith(f"{brand.COMMAND} {mode} --case texas2k --edit ") and len(rep["edits"]) == 3
    assert rep["mcp"] == {"name": mode, "arguments": {"case": "texas2k", "edits": rep["mcp"]["arguments"]["edits"]}}
    out = _cli(capsys, rep["cli"])
    assert out["converged"]
    assert abs(out["summary"]["max_loading"] - ui["summary"]["max_loading"]) <= 0.05 + 1e-9
    if mode == "ac":
        assert abs(out["summary"]["losses_mw"] - ui["summary"]["losses_mw"]) <= 0.05 + 1e-9
    # the OPF on the same edits: the studio's lambda, from the copied OPF command
    opf = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    cli_opf = _cli(capsys, client.post(f"/api/sessions/{sid}/reproduce", json={"command": "opf"}).json()["cli"])
    assert abs(cli_opf["lambda"] - opf["lambda"]) <= 1e-3
    # and the MCP call's arguments are the same edits the command line carries
    assert [parse_edit(e) for e in rep["edits"]] == [parse_edit(e) for e in rep["mcp"]["arguments"]["edits"]]


def test_copy_as_cli_reproduces_a_session_with_structural_edits(client, capsys):
    """The Build tool's edits (docs/flexibility.md, "The Build tool"), sent as the studio sends them (a branch or unit is
    its position in the payload): a substation, a line to it and a unit there, a load at the far end, the most loaded 345
    kV line and a large unit removed. Each lists with a person's label; the copied command, run as typed, gives the
    studio's max loading and the OPF's lambda; undoing every edit gives back the case's state and network."""
    created = client.post("/api/sessions", json={"case": "texas2k", "mode": "dc"}).json()
    sid, net, st0 = created["network"]["session"], created["network"], created["state"]
    s = Session("texas2k")
    k = _345(s)
    g = int(np.flatnonzero(s.state.gen_on & (s.case.gen[:, PMAX] > 200))[0])
    b = net["buses"]["kv"].index(345.0)
    num, new = net["buses"]["id"][b], max(net["buses"]["id"]) + 1
    ops = [
        {"op": "add_bus", "name": "Build test 345", "number": new, "kv": 345, "lon": net["buses"]["lon"][b] + 0.3,
         "lat": net["buses"]["lat"][b] + 0.2, "area": net["buses"]["area"][b], "zone": net["buses"]["zone"][b]},
        {"op": "add_branch", "name": "Build tie 1", "from": new, "to": num, "kind": "line", "x": 0.0083, "r": 0.0009,
         "b": 0.12, "rate": 1190.0},
        {"op": "add_gen", "name": "Build unit 1", "bus": new, "pmax": 500.0, "p": 500.0, "fuel": "gas", "cost": 24.88},
        {"op": "add_load", "name": "Build load 1", "bus": num, "pd": 120.0},
        {"op": "remove", "branch": k},
        {"op": "remove", "gen": g},
    ]
    for op in ops:
        r = client.post(f"/api/sessions/{sid}/edit", json=op)
        assert r.status_code == 200, r.text
    ui = r.json()["result"]
    labels = [e["plain"] for e in _history(client, sid)["undo"]]
    assert labels[0].startswith("Add bus Build test 345") and labels[2].startswith("Add unit Build unit 1")
    assert labels[4].startswith("Remove ") and " – " in labels[4] and labels[5].startswith("Remove ")
    rep = client.post(f"/api/sessions/{sid}/reproduce", json={"command": "dc"}).json()
    assert len(rep["edits"]) == len(ops) and f"remove branch={k}" in rep["edits"] and f"remove gen={g}" in rep["edits"]
    out = _cli(capsys, rep["cli"])
    assert out["converged"] and abs(out["summary"]["max_loading"] - ui["summary"]["max_loading"]) <= 0.05 + 1e-9
    opf = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    cli_opf = _cli(capsys, client.post(f"/api/sessions/{sid}/reproduce", json={"command": "opf"}).json()["cli"])
    assert abs(cli_opf["lambda"] - opf["lambda"]) <= 1e-3
    for _ in ops:
        assert client.post(f"/api/sessions/{sid}/undo").status_code == 200
    back = client.get(f"/api/sessions/{sid}/state").json()["state"]
    assert {k: v for k, v in back.items() if k != "version"} == {k: v for k, v in st0.items() if k != "version"}
    again = client.get(f"/api/sessions/{sid}/network").json()
    assert again["removed"] == {} and not any(again["buses"]["user"]) and not any(again["gens"]["user"])
    for kind in ("buses", "branches", "gens"):
        assert again[kind]["key"] == net[kind]["key"]


def test_reproduce_names_the_engine_when_the_session_moved_it(client):
    from chatlmp.approx import engine_defaults

    other = "kernel" if engine_defaults()["dc"] == "pypsa" else "pypsa"  # CHATLMP_ENGINE may have moved the default
    sid = _session(client)
    client.post(f"/api/sessions/{sid}/edit", json={"op": "gen_status", "gen": 4, "on": False})
    client.put(f"/api/sessions/{sid}/approximations", json={"engine": other})
    r = client.post(f"/api/sessions/{sid}/reproduce", json={"command": "dc"}).json()
    assert f" --engine {other} " in r["cli"] and r["mcp"]["arguments"]["engine"] == other
    assert client.post(f"/api/sessions/{sid}/reproduce", json={"command": "n1"}).status_code == 422


def test_copy_as_cli_reproduces_the_security_constrained_prices(client, capsys):
    """The OPF tool's security-constrained mode: the copy is `scopf` with the run's own options as flags (and as the MCP
    call's arguments), and the command gives the studio's lambda and binding pairs."""
    sid = _session(client)
    s = Session("texas2k")
    k = _345(s)
    for op in ({"op": "set", "branch": k, "rate": round(0.8 * float(s.case.branch[k, RATE_A]), 2)},
               {"op": "gen_status", "gen": 1, "on": False}):
        assert client.post(f"/api/sessions/{sid}/edit", json=op).status_code == 200
    opts = {"contingencies": "n1", "reserves": "fixed", "reference": "load", "penalty": 4000.0, "monitor_min_kv": 345.0}
    ui = client.post(f"/api/sessions/{sid}/scopf", json=opts).json()
    shown = ui["scopf"]["options"]  # what the map's result carries, and the UI sends back
    rep = client.post(f"/api/sessions/{sid}/reproduce", json={"command": "scopf", "options": shown}).json()
    for flag in ("--reserves fixed", "--reference load", "--penalty 4000", "--monitor-min-kv 345"):
        assert flag in rep["cli"], rep["cli"]
    assert "--contingencies" not in rep["cli"]  # the default is no flag
    # a default `chatlmp mcp` does not list scopf (mcp.CORE): the call goes through the `run` tool it does list, and the
    # server reads the copied arguments as the scopf command with valid inputs
    import io

    from chatlmp.agent.mcp import Server

    srv = Server(io.BytesIO())
    listed = {t["name"] for t in srv.tool_list()}
    assert "run" in listed and "scopf" not in listed
    assert rep["mcp"]["name"] == "run" and rep["mcp"]["arguments"]["command"] == "scopf"
    op, given = srv._run_target(rep["mcp"]["arguments"])
    assert op.name == "scopf" and op.input.model_validate(given)
    assert {k: given[k] for k in opts if k != "contingencies"} == {k: v for k, v in opts.items() if k != "contingencies"}
    assert given["case"] == "texas2k" and len(given["edits"]) == 2
    out = _cli(capsys, rep["cli"])
    assert abs(out["lambda"] - ui["scopf"]["lambda"]) <= 1e-3
    assert out["summary"]["binding_pairs"] == ui["scopf"]["binding_pairs"]


HOSTILE = ["back\\slash", "trail\\", "two words", "it's", 'say "hi"', "$HOME", "$(id)", "`id`", "a!b", "semi;colon",
           "pipe|x", "amp&x", "star*", "~home", "#hash", "tab\tx", "eq=x", "-lead", "{json}", "123", "true", "null", "é"]


@pytest.mark.parametrize("name", HOSTILE)
def test_a_name_survives_the_copied_command(name):
    """`shorthand` then the shell word Copy as CLI writes, read back by the shell (POSIX words) and by `parse_edit`:
    the same op, whatever the name holds."""
    import subprocess

    from chatlmp.agent.commands.edit import shell_word, shorthand

    op = {"op": "set", "load": name, "pd": 275.0}
    line = f"--edit {shell_word(shorthand(op))}"
    words = shlex.split(line)
    assert words[0] == "--edit" and len(words) == 2 and parse_edit(words[1]) == parse_edit(op)
    sh = subprocess.run(["/bin/sh", "-c", f"printf '%s\\0' {line}"], capture_output=True, text=True, check=True)
    assert sh.stdout.split("\0")[:2] == ["--edit", words[1]]
