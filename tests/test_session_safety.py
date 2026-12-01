"""Session safety: uploaded cost tables stay with their session and its edit log, readers never see a network half
built or a view stored under the wrong version, an edit's reply describes only its own step, and a refused edit-list
rewrite changes nothing (docs/flexibility.md, "API"; docs/import.md, "Costs")."""
import json
import shlex
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp import brand
from chatlmp.agent.cli import main
from chatlmp.api.app import app
from chatlmp.api.deps import store
from chatlmp.model.costs import quadratic_coeffs
from chatlmp.session import Session

pytestmark = pytest.mark.cases("ieee118")


@pytest.fixture(scope="module")
def client():
    return TestClient(app, base_url="http://127.0.0.1")


def _open(client) -> tuple[str, dict]:
    r = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"})
    assert r.status_code == 200, r.text
    return r.json()["network"]["session"], r.json()["network"]


def _costs_csv(ng: int, cost: float) -> bytes:
    return ("gen,cost\n" + "\n".join(f"{g + 1},{cost + 0.01 * g:.2f}" for g in range(ng))).encode()


def _c1(sid: str) -> np.ndarray:
    s = store.get(sid)
    with s.lock:
        return quadratic_coeffs(s.gencost(), s.case.ng)[1]


def _cli(capsys, line: str) -> dict:
    words = shlex.split(line)
    assert words[0] == brand.COMMAND
    capsys.readouterr()
    assert main(words[1:]) == 0
    return json.loads(capsys.readouterr().out)


# ---- uploaded cost tables -------------------------------------------------------------------------------------
def test_uploaded_cost_tables_stay_with_their_session(client, capsys):
    """Two sessions on one case load different cost tables: each prices with its own across a rating edit and its
    undo, a new session sees neither, the export carries the session's, and Copy as CLI replays it."""
    a, net = _open(client)
    b, _ = _open(client)
    ng = len(net["gens"]["bus"])
    case_c1 = _c1(a)
    assert client.put(f"/api/sessions/{a}/costs/a.csv", content=_costs_csv(ng, 77.0)).status_code == 200
    assert client.put(f"/api/sessions/{b}/costs/b.csv", content=_costs_csv(ng, 5.0)).status_code == 200
    assert _c1(a)[0] == pytest.approx(77.0) and _c1(b)[0] == pytest.approx(5.0)
    c, fresh = _open(client)
    assert "uploaded" not in fresh["case"]["cost_models"]
    assert np.allclose(_c1(c), case_c1)
    opf_a = client.post(f"/api/sessions/{a}/opf", json={}).json()
    # a rating edit rebuilds the session's view: the table stays, as does its label
    r = client.post(f"/api/sessions/{a}/edit?solve=none", json={"op": "set", "branch": 0, "rate": 9999.0})
    assert r.status_code == 200, r.text
    assert r.json()["state"]["cost_model"] == "uploaded"
    assert _c1(a)[0] == pytest.approx(77.0) and _c1(b)[0] == pytest.approx(5.0)
    assert "uploaded" in client.get(f"/api/sessions/{a}/network").json()["case"]["cost_models"]
    # the export writes the session's table into the network's own cost columns
    n = store.get(a).export_network()
    assert n.generators["marginal_cost"].iloc[0] == pytest.approx(77.0)
    # Copy as CLI replays it: the same OPF objective from the copied command
    opf_a = client.post(f"/api/sessions/{a}/opf", json={}).json()
    rep = client.post(f"/api/sessions/{a}/reproduce", json={"command": "opf"}).json()
    assert "cost_model" in rep["cli"] and "file=" in rep["cli"]
    assert rep["mcp"]["arguments"]["edits"][0]["costs"]
    cli = _cli(capsys, rep["cli"])
    assert cli["summary"]["cost_per_h"] == pytest.approx(opf_a["summary"]["cost_per_h"], abs=1.0)
    assert cli["lambda"] == pytest.approx(opf_a["lambda"], abs=1e-3) and cli["summary"]["cost_model"] == "uploaded"
    # undo the rating edit: still the table; undo the load: the case's costs again
    assert client.post(f"/api/sessions/{a}/undo").status_code == 200
    assert _c1(a)[0] == pytest.approx(77.0)
    assert client.post(f"/api/sessions/{a}/undo").json()["state"]["cost_model"] == "case"
    assert np.allclose(_c1(a), case_c1) and _c1(b)[0] == pytest.approx(5.0)
    # switching away and back by name picks the session's table up again (the OPF tool's cost model control)
    assert client.post(f"/api/sessions/{b}/edit?solve=none", json={"op": "cost_model", "model": "case"}).status_code == 200
    assert np.allclose(_c1(b), case_c1)
    assert client.post(f"/api/sessions/{b}/edit?solve=none",
                       json={"op": "cost_model", "model": "uploaded"}).status_code == 200
    assert _c1(b)[0] == pytest.approx(5.0)


def test_a_snapshot_carries_the_uploaded_table(client):
    """A snapshot of a session on uploaded costs opens elsewhere with them (its log holds the table)."""
    a, net = _open(client)
    ng = len(net["gens"]["bus"])
    assert client.put(f"/api/sessions/{a}/costs/a.csv", content=_costs_csv(ng, 61.0)).status_code == 200
    snap = client.post(f"/api/sessions/{a}/snapshot", json={}).json()
    b, _ = _open(client)  # another session's table, loaded since, is not the snapshot's
    assert client.put(f"/api/sessions/{b}/costs/b.csv", content=_costs_csv(ng, 5.0)).status_code == 200
    r = client.post("/api/sessions", json={"snapshot": snap["snapshot"]})
    assert r.status_code == 200, r.text
    other = r.json()["network"]["session"]
    assert r.json()["state"]["cost_model"] == "uploaded" and _c1(other)[0] == pytest.approx(61.0)


def test_the_cost_file_argument_replays_a_table(tmp_path, capsys):
    """`cost_model model=… file=<json>` reads a table of unit name → gencost row in the caller's directory; an
    unknown model without a table is refused."""
    s = Session("ieee118")
    names = [str(x) for x in s.view.gen_names]
    table = {nm: [2, 0, 0, 3, 0.0, 33.0, 0.0] for nm in names}
    p = tmp_path / "costs.json"
    p.write_text(json.dumps(table))
    out = _cli(capsys, f"{brand.COMMAND} opf --case ieee118 --edit 'cost_model model=mine file={p}'")
    assert out["lambda"] == pytest.approx(33.0, abs=0.01)
    capsys.readouterr()
    assert main(["opf", "--case", "ieee118", "--edit", "cost_model model=uploaded"]) == 2
    assert "unknown cost model" in capsys.readouterr().out


def test_gencost_refuses_a_missing_model():
    s = Session("ieee118")
    s.state.cost_model = "nope"
    with pytest.raises(ValueError, match="cost model 'nope'"):
        s.gencost()


# ---- readers and writers under the session's lock ---------------------------------------------------------------
class _Gate:
    """Pauses the first call of a wrapped function from the thread that arms it, until released (or a timeout)."""

    def __init__(self):
        self.reached, self.go, self.thread = threading.Event(), threading.Event(), None

    def wrap(self, fn):
        def inner(*a, **kw):
            out = fn(*a, **kw)
            if threading.current_thread() is self.thread and not self.reached.is_set():
                self.reached.set()
                self.go.wait(5)
            return out
        return inner


def test_a_reader_never_stores_a_view_under_the_wrong_version(monkeypatch):
    """A reader builds the edited view while an edit is waiting to land: the view it keeps is the network's, never the
    previous network's under the new version (the solves would run on a stale network)."""
    from chatlmp.pypsa_model import edits

    s = Session("ieee118")
    s.apply({"op": "add_bus", "name": "X1", "number": 99001, "kv": 138, "lon": -90.0, "lat": 40.0})
    s._edited = None  # the cache empty, as after an undo
    gate = _Gate()
    monkeypatch.setattr(edits, "edited_view", gate.wrap(edits.edited_view))
    done = []

    def reader():
        gate.thread = threading.current_thread()
        done.append(s.case.nb)

    def writer():
        s.apply({"op": "add_bus", "name": "X2", "number": 99002, "kv": 138, "lon": -90.1, "lat": 40.1})

    rt = threading.Thread(target=reader)
    rt.start()
    assert gate.reached.wait(5)
    wt = threading.Thread(target=writer)
    wt.start()
    time.sleep(0.3)  # the writer is at the lock (or, unlocked, has applied its edit)
    gate.go.set()
    rt.join(5)
    wt.join(5)
    assert not rt.is_alive() and not wt.is_alive()
    assert list(map(str, s.view.bus_names)) == list(map(str, s.net.buses.index))
    assert s.case.nb == len(s.net.buses) == 120


def test_the_network_payload_is_one_version(client, monkeypatch):
    """GET …/network while a structural edit lands: one network version throughout the payload."""
    from chatlmp.present import results as serialize  # the payload builders (api.serialize re-exports them)

    sid, _ = _open(client)
    gate = _Gate()
    monkeypatch.setattr(serialize, "_network_payload", gate.wrap(serialize._network_payload))
    got = {}

    def reader():
        got["net"] = client.get(f"/api/sessions/{sid}/network").json()

    def writer():
        got["edit"] = client.post(f"/api/sessions/{sid}/edit?solve=none",
                                  json={"op": "add_bus", "name": "X1", "number": 99001, "kv": 138,
                                        "lon": -90.0, "lat": 40.0})

    # the TestClient runs each request in a worker thread of its own: arm the gate from the request's thread
    real = serialize.network_payload

    def armed(s):
        if gate.thread is None:
            gate.thread = threading.current_thread()
        return real(s)

    import chatlmp.api.app as api_app

    monkeypatch.setattr(api_app, "network_payload", armed)
    rt = threading.Thread(target=reader)
    rt.start()
    assert gate.reached.wait(5)
    wt = threading.Thread(target=writer)
    wt.start()
    time.sleep(0.3)
    gate.go.set()
    rt.join(10)
    wt.join(10)
    assert got["edit"].status_code == 200, got["edit"].text
    p = got["net"]
    assert len(p["buses"]["id"]) == len(p["buses"]["key"]) == len(p["buses"]["kv"])
    assert (p["network_version"] == 0) == (len(p["buses"]["id"]) == 118)


def test_a_failure_after_the_change_reverts_the_edit(monkeypatch):
    """Whatever fails after the network changed (here, what the edit islands) puts the network, the state, the version
    and the log back as they were."""
    s = Session("ieee118")
    s.apply({"op": "add_bus", "name": "X1", "number": 99001, "kv": 138, "lon": -90.0, "lat": 40.0})
    nb, version, ops = len(s.net.buses), s.version, s.edit_ops()

    def boom(*a, **kw):
        raise RuntimeError("injected")

    monkeypatch.setattr(Session, "_islanded", boom)
    with pytest.raises(RuntimeError):
        s.apply({"op": "add_branch", "name": "X1 tie", "from": 99001, "to": 1, "kind": "line", "x": 0.01})
    assert "X1 tie" not in s.net.lines.index and len(s.net.buses) == nb
    assert s.version == version and s.edit_ops() == ops and len(s.state.branch_on) == s.case.nl
    assert s.view.case.nl == len(s.net.lines) + len(s.net.transformers)
    monkeypatch.undo()
    s.undo()  # takes back the add_bus, the last edit the log holds
    assert "X1" not in s.net.buses.index and s.edit_ops() == []


def test_two_undos_in_flight_each_patch_their_own_step(client, monkeypatch):
    """Two undos at once: each reply's patch spans its own network step and carries that step's rows, so a client
    applying both in version order ends at the server's ratings."""
    sid, _ = _open(client)
    for k in (0, 1):
        assert client.post(f"/api/sessions/{sid}/edit?solve=none",
                           json={"op": "set", "branch": k, "rate": 11.0 + k}).status_code == 200
    s = store.get(sid)
    real = Session.undo
    first, second = threading.Event(), threading.Event()
    calls = []

    def undo(self):
        calls.append(1)
        if len(calls) == 1:
            first.set()
            second.wait(0.5)  # unlocked, the other undo arrives here having read the version first
        else:
            second.set()
        return real(self)

    monkeypatch.setattr(Session, "undo", undo)
    out = []

    def go():
        out.append(client.post(f"/api/sessions/{sid}/undo?solve=none").json())

    t1 = threading.Thread(target=go)
    t1.start()
    assert first.wait(5)
    t2 = threading.Thread(target=go)
    t2.start()
    t1.join(10)
    t2.join(10)
    patches = sorted((p["patch"] for p in out), key=lambda p: p["from"])
    assert [(p["from"], p["to"]) for p in patches] == [(2, 3), (3, 4)]
    assert [p["branch"]["rows"] for p in patches] == [[1], [0]]
    rate = [float(x) for x in s.case.branch[:2, 5]]
    assert [p["branch"]["rate"][0] for p in patches] == pytest.approx([rate[1], rate[0]], abs=0.05)


# ---- a refused edit-list rewrite --------------------------------------------------------------------------------
def test_a_rewrite_failing_while_it_undoes_puts_everything_back(monkeypatch):
    """Should an undo inside a rewrite fail, the undos already made are redone: the history, the redo list and the
    version are as they were."""
    s = Session("ieee118")
    for k in range(3):
        s.apply({"op": "set", "branch": k, "rate": 50.0 + k})
    s.apply({"op": "set", "branch": 9, "rate": 70.0})
    s.undo()  # a redo the rewrite must keep
    ops, future, version = s.edit_ops(), [e.op for e in s.future], s.version
    real, calls = Session.undo, []

    def undo(self):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("injected")
        return real(self)

    monkeypatch.setattr(Session, "undo", undo)
    with pytest.raises(RuntimeError):
        s.rewrite(ops[:1])
    monkeypatch.undo()
    assert s.edit_ops() == ops and [e.op for e in s.future] == future and s.version == version
    assert [float(x) for x in s.case.branch[:3, 5]] == [50.0, 51.0, 52.0]


def test_a_refused_rewrite_changes_nothing(client):
    """A rewrite refused by its own edits keeps the results, the version and the running jobs."""
    sid, net = _open(client)
    s = store.get(sid)
    g = int(np.argmax(net["gens"]["pmax"]))
    pmax = net["gens"]["pmax"][g]
    for op in ({"op": "set", "gen": g, "pmax": 2 * pmax}, {"op": "set", "gen": g, "pmin": 1.5 * pmax}):
        assert client.post(f"/api/sessions/{sid}/edit?solve=none", json=op).status_code == 200
    assert client.post(f"/api/sessions/{sid}/opf", json={}).status_code == 200
    release = threading.Event()
    job = s.start_task("transfer", lambda job: release.wait(10))
    h = client.get(f"/api/sessions/{sid}/state").json()["history"]
    opf, version, nv = s.last_opf, s.version, s.net_version
    ops = [e["op"] for e in h["undo"]]
    r = client.put(f"/api/sessions/{sid}/edits", json={"edits": ops[1:], "version": h["version"]})
    release.set()
    assert r.status_code == 400 and "pmin" in r.json()["detail"]
    assert s.last_opf is opf and s.version == version == h["version"] and s.net_version == nv
    assert not job.cancelled()
    assert [e["op"] for e in client.get(f"/api/sessions/{sid}/state").json()["history"]["undo"]] == ops
