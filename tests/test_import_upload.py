"""Uploads end to end through the API: create, send files, import, open a session, run every tool, load costs,
delete. Uploads land in $CHATLMP_DATA/uploads/ and each test deletes what it made."""
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.api.app import app
from chatlmp.cases import get_provider
from chatlmp.config import CASES_DIR

CASE118 = CASES_DIR / "ieee118" / "case118.m"
TEXAS = CASES_DIR / "texas2k"


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def upload(client, files: dict[str, bytes], title="test upload"):
    uid = client.post("/api/uploads", json={"title": title}).json()["id"]
    for name, data in files.items():
        r = client.put(f"/api/uploads/{uid}/files/{name}", content=data)
        assert r.status_code == 200, r.text
    r = client.post(f"/api/uploads/{uid}/import")
    return uid, r


@pytest.fixture
def uploads(client):
    made = []
    yield made
    for uid in made:
        client.delete(f"/api/uploads/{uid}")


def _need(p: Path):
    if not p.is_file():
        pytest.skip(f"{p} missing")


def test_matpower_upload_runs_every_tool(client, uploads):
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["format"] == "matpower" and rep["counts"]["buses"] == 118
    cid = r.json()["case"]["id"]
    cases = {c["id"]: c for c in client.get("/api/cases").json()["cases"]}
    assert cases[cid]["available"] and cases[cid]["uploaded"]
    s = client.post("/api/sessions", json={"case": cid, "mode": "ac"}).json()
    sid = s["network"]["session"]
    imp = s["network"]["imported"]
    assert imp["placement"] == "schematic" and imp["format"] == "MATPOWER"
    # the core's own fields only: a plug-in's link to a market sends its block through `Plugin.network_payload`
    assert set(imp) == {"upload", "files", "format", "report", "placement", "cost_notice", "contingencies",
                        "contingency_source", "monitor"}, sorted(imp)
    assert s["result"]["converged"]
    assert client.post(f"/api/sessions/{sid}/edit?solve=dc", json={"op": "branch_status", "branch": 5, "on": False}).status_code == 200
    assert client.post(f"/api/sessions/{sid}/undo").status_code == 200
    r = client.post(f"/api/sessions/{sid}/ptdf", json={"source": {"kind": "bus", "id": 10}, "sink": {"kind": "bus", "id": 80}})
    assert r.status_code == 200 and r.json()["max_abs"] > 0
    r = client.post(f"/api/sessions/{sid}/contingency", json={"ac_top_k": 5, "limit": 5}).json()
    assert r["screened"] == 186 and r["ac_confirmed"] == 5
    assert client.get(f"/api/sessions/{sid}/contingency/sets").json()["imported"] is None
    r = client.post(f"/api/sessions/{sid}/opf", json={})
    assert r.status_code == 200, r.text
    assert set(s["network"]["case"]["cost_models"]) == {"default", "case"}


def test_costs_csv_and_default_notice(client, uploads):
    """A model without costs gets the default model and its notice; a CSV switches the OPF to real costs."""
    _need(CASE118)
    text = CASE118.read_text()
    no_cost = text[: text.index("%% generator cost data")] if "%% generator cost data" in text else text
    uid, r = upload(client, {"nocost.m": no_cost.encode()})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    s = client.post("/api/sessions", json={"case": r.json()["case"]["id"]}).json()
    sid = s["network"]["session"]
    assert s["network"]["imported"]["cost_notice"]
    assert s["state"]["cost_model"] == "default"
    lam0 = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    buses = s["network"]["buses"]["id"]
    gb = sorted({buses[b] for b in s["network"]["gens"]["bus"]})
    csv = "bus,id,cost\n" + "\n".join(f"{b},1,{10 + k}" for k, b in enumerate(gb))
    r = client.put(f"/api/sessions/{sid}/costs/costs.csv", content=csv.encode())
    assert r.status_code == 200, r.text
    assert r.json()["cost_model"] == "uploaded" and r.json()["report"]["counts"]["generator costs"] == len(gb)
    lam1 = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    assert lam1 != lam0
    # the CSV is kept with the upload, so a re-import restores the uploaded costs
    r = client.post(f"/api/uploads/{uid}/import").json()
    s2 = client.post("/api/sessions", json={"case": r["case"]["id"]}).json()
    assert s2["state"]["cost_model"] == "uploaded"


def test_a_new_session_opens_on_costs_kept_with_the_upload(client, uploads):
    """Costs loaded into one session and kept with the upload come back in the next session on the case, with no
    re-import or restart; the first session keeps working on its own table."""
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    csv = "gen,cost\n" + "\n".join(f"{g},{70 + g}" for g in range(1, 55))
    assert client.put(f"/api/sessions/{sid}/costs/costs.csv", content=csv.encode()).status_code == 200
    s2 = client.post("/api/sessions", json={"case": cid}).json()
    assert "uploaded" in s2["network"]["case"]["cost_models"] and s2["state"]["cost_model"] == "uploaded"
    one = client.post(f"/api/sessions/{sid}/opf", json={}).json()
    two = client.post(f"/api/sessions/{s2['network']['session']}/opf", json={}).json()
    assert one["summary"]["cost_model"] == two["summary"]["cost_model"] == "uploaded"
    assert one["lambda"] == pytest.approx(two["lambda"], abs=1e-6)


def test_aux_upload_has_coordinates(client, uploads):
    _need(TEXAS / "Texas2000_June2016.AUX")
    uid, r = upload(client, {"Texas2000_June2016.AUX": (TEXAS / "Texas2000_June2016.AUX").read_bytes()})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["format"] == "aux" and rep["counts"]["buses"] == 2007
    s = client.post("/api/sessions", json={"case": r.json()["case"]["id"], "mode": "ac"}).json()
    assert s["network"]["case"]["geo"] and s["network"]["imported"]["placement"] == "aux-substations"
    assert s["result"]["converged"]
    assert "case" in s["network"]["case"]["cost_models"]


def test_delete_closes_sessions_and_files(client):
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    d = client.delete(f"/api/uploads/{uid}").json()
    assert d["sessions_closed"] == 1
    assert client.get(f"/api/sessions/{sid}/state").status_code == 404
    assert cid not in {c["id"] for c in client.get("/api/cases").json()["cases"]}
    with pytest.raises(KeyError):
        get_provider(cid)


def test_delete_leaves_nothing_derived_from_the_upload(client):
    """Everything derived from an upload stays under it and goes with it (docs/import.md): its schematic layout too,
    which used to land in the shared `cache/` and outlive the delete."""
    from chatlmp.cases.uploads import upload_path
    from chatlmp.config import DATA

    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    assert r.status_code == 200, r.text
    sid = client.post("/api/sessions", json={"case": r.json()["case"]["id"]}).json()["network"]["session"]
    assert client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).status_code == 200
    layouts = [p for p in DATA.rglob(f"layout-*") if uid in str(p)]
    assert layouts and all(upload_path(uid) in p.parents for p in layouts)
    assert client.delete(f"/api/uploads/{uid}").status_code == 200
    assert not [p for p in DATA.rglob("*") if uid in p.name or uid in str(p.relative_to(DATA))]


def test_bad_upload_says_why(client, uploads):
    uid, r = upload(client, {"notes.txt": b"hello"})
    uploads.append(uid)
    assert r.status_code == 422 and "no network model" in r.json()["detail"]


# A name that had to change carries a hash of the original (`-<8 hex>`), so two names never collapse into one stored
# file (they did: 站.m and 厂.m were both `_.m`, the second replacing the first); letters of any script are kept.
@pytest.mark.parametrize("name,stored", [
    ("../../evil.m", "evil.m"), ("..\\..\\evil.m", "evil.m"), ("a/b/c.raw", "c.raw"), (".hidden.aux", r"hidden-\h{8}\.aux"),
    ("..", r"file-\h{8}"), ("", r"file-\h{8}"), ("case 118 (v2).m", r"case 118 \(v2\)\.m"),
    ("x;rm -rf $HOME.m", r"x_rm -rf _HOME-\h{8}\.m"), ("站.m", "站.m"),
    ("é" * 200 + ".m", "é{1,109}-" + r"\h{8}\.m")])  # a long name is cut before its extension
def test_safe_name_is_flat_and_harmless(name, stored):
    import re

    from chatlmp.cases.uploads import NAME_BYTES, safe_name

    got = safe_name(name)
    assert re.fullmatch(stored.replace(r"\h", "[0-9a-f]"), got), got
    assert len(got) <= 120 and len(got.encode()) <= NAME_BYTES and "/" not in got and not got.startswith(".")


def test_file_names_are_sanitized(client, uploads):
    """Names the route takes (no `/` in them) are stored flat inside the upload's `files/`. A name with an encoded
    `/` does not even reach the route: what answers it (404, or 405 from the built frontend's static files when
    `frontend/dist` exists) depends on the install, but nothing is written anywhere, which is what is checked."""
    import re

    from chatlmp.cases.uploads import files, upload_path

    uid = client.post("/api/uploads", json={}).json()["id"]
    uploads.append(uid)
    kept = []
    for name, stored in (("..evil.m", r"evil-[0-9a-f]{8}\.m"), ("..\\..\\evil2.m", r"evil2\.m"),
                         (".hidden.aux", r"hidden-[0-9a-f]{8}\.aux")):  # a changed name carries its original's hash
        r = client.put(f"/api/uploads/{uid}/files/{name}", content=b"x")
        assert r.status_code == 200, (name, r.text)
        assert re.fullmatch(stored, r.json()["name"]) and (upload_path(uid) / "files" / r.json()["name"]).is_file(), name
        kept.append(r.json()["name"])
    r = client.put(f"/api/uploads/{uid}/files/..%2F..%2Fevil3.m", content=b"x")
    assert r.status_code != 200
    root = upload_path(uid).parent.parent
    assert not any((root / n).exists() or (root.parent / n).exists() for n in ("evil.m", "evil2.m", "evil3.m"))
    assert all(p.parent == upload_path(uid) / "files" and not p.name.startswith(".") for p in files(uid))
    assert sorted(p.name for p in files(uid)) == sorted(kept)


DEMO = Path(__file__).parent / "fixtures" / "psse"


def test_contingency_files_run_through_the_n1_job(client, uploads):
    """Texas2k (.m + AUX companion) with the demo .con/.mon/.sub: the imported list runs as a background full-AC job
    on the worker pool (which loads the upload by id), restricted to the monitored set."""
    _need(TEXAS / "Texas2000_June2016.m")
    files = {"Texas2000_June2016.m": (TEXAS / "Texas2000_June2016.m").read_bytes(),
             "Texas2000_June2016.AUX": (TEXAS / "Texas2000_June2016.AUX").read_bytes()}
    for ext in ("con", "mon", "sub"):
        files[f"texas2k_demo.{ext}"] = (DEMO / f"texas2k_demo.{ext}").read_bytes()
    uid, r = upload(client, files)
    uploads.append(uid)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["counts"]["contingencies"] >= 4
    s = client.post("/api/sessions", json={"case": r.json()["case"]["id"], "mode": "ac"}).json()
    imp = s["network"]["imported"]
    assert imp["placement"] == "aux-substations" and s["network"]["case"]["geo"]
    assert imp["monitor"]["interfaces"] == ["WEST-SCENT", "EAST-COAST"]
    assert "uploaded" in s["network"]["case"]["cost_models"]  # the AUX Gen cost fields
    sid = s["network"]["session"]
    sets = client.get(f"/api/sessions/{sid}/contingency/sets").json()
    bkv, br = s["network"]["buses"]["kv"], s["network"]["branches"]
    n345 = sum(1 for f, t, on in zip(br["f"], br["t"], s["state"]["branch_on"]) if bkv[f] == bkv[t] == 345 and on)
    assert sets["imported"]["count"] == n345 + 4  # SINGLE BRANCH IN 'EHV' (both ends inside) plus the explicit ones
    job = client.post(f"/api/sessions/{sid}/contingency/jobs", json={"source": "imported", "limit": 3000}).json()
    assert job["job"]["source"] == "imported" and job["job"]["monitored"]
    for _ in range(600):
        job = client.get(f"/api/sessions/{sid}/contingency/jobs/current?limit=3000").json()
        if job["job"]["state"] in ("done", "failed", "cancelled"):
            break
        __import__("time").sleep(0.2)
    assert job["job"]["state"] == "done", job["job"]
    assert job["ac_confirmed"] == job["screened"] == sets["imported"]["count"]
    names = {i["label"]: i for i in job["items"]}
    assert {"CASTELL-SA33 DOUBLE", "UNIT 1735 TRIP", "NUCLEAR 1593 + LINE"} <= set(names)
    assert names["UNIT 1735 TRIP"]["gens"] and not names["UNIT 1735 TRIP"]["branches"]
    assert len(names["CASTELL-SA33 DOUBLE"]["branches"]) == 2
    kv = s["network"]["branches"]["kv"]
    for i in job["items"]:
        if i["ac"] and i["ac"]["converged"]:
            assert all(kv[o["branch"]] == 345 for o in i["ac"]["overloads"])  # monitored set only


def test_cgmes_n1_on_the_worker_pool_matches_the_serial_run(client, uploads):
    """CGMES SmallGrid (194 AC outages, so the job uses the pool): each worker re-imports the upload by id in its own
    process, with its own hash seed, and applies the parent's outage, dispatch and status rows to its copy. Every
    outage must give the serial run's result."""
    from chatlmp.engine import parallel
    from chatlmp.session import Session

    src = CASES_DIR / "cgmes" / "cgmes3-smallgrid"
    _need(src / "SmallGrid_EQ.xml")
    if parallel.workers() < 2:
        pytest.skip("one worker: the job runs serially")
    uid, r = upload(client, {p.name: p.read_bytes() for p in sorted(src.glob("*.xml"))})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    s = Session(r.json()["case"]["id"])
    with s.lock:
        serial = s._n1_job(None).run(parallel=False)
        pool = s._n1_job(None).run(parallel=True)
    if parallel.FALLBACK:
        pytest.skip(f"no process pool here: {parallel.FALLBACK}")
    assert serial.total == pool.total > 40 and serial.state == pool.state == "done"

    def results(job):
        return {(o.opened, o.gens): o.ac for o in job.outages if o.ac is not None}

    a, b = results(serial), results(pool)
    assert a.keys() == b.keys() and len(a) == serial.total
    differ = [k for k in a if a[k]["converged"] != b[k]["converged"]
              or a[k]["max_loading"] != pytest.approx(b[k]["max_loading"], abs=1e-6)]
    assert not differ, f"{len(differ)} of {len(a)} outages differ, e.g. {differ[:3]}"


def test_texas2k_raw_upload_with_aux_coordinates_and_demo_contingencies(client, uploads):
    _need(TEXAS / "Texas2000_June2016.RAW")
    files = {"Texas2000_June2016.RAW": (TEXAS / "Texas2000_June2016.RAW").read_bytes(),
             "Texas2000_June2016.AUX": (TEXAS / "Texas2000_June2016.AUX").read_bytes(),
             "texas2k_demo.con": (DEMO / "texas2k_demo.con").read_bytes()}
    uid, r = upload(client, files, "Texas2k from RAW")
    uploads.append(uid)
    assert r.status_code == 200, r.text
    rep = r.json()["report"]
    assert rep["format"] == "psse-raw" and rep["version"] == "32"
    s = client.post("/api/sessions", json={"case": r.json()["case"]["id"], "mode": "ac"}).json()
    assert s["result"]["converged"]
    assert s["network"]["imported"]["placement"] == "aux-substations"
    assert s["state"]["cost_model"] == "uploaded"  # the AUX Gen cost fields
    sid = s["network"]["session"]
    # without the .sub, SINGLE BRANCH IN SUBSYSTEM 'EHV' has nothing to expand: the report says so
    assert any("EHV" in (w["message"] + " ".join(w["examples"])) for w in rep["warnings"]), rep["warnings"]
    out = client.post(f"/api/sessions/{sid}/contingency", json={"source": "imported", "limit": 10}).json()
    assert out["screened"] == out["ac_confirmed"] == 4


def test_untitled_upload_takes_the_model_name_and_bad_files_say_why(client, uploads):
    _need(CASE118)
    uid = client.post("/api/uploads", json={}).json()["id"]
    uploads.append(uid)
    client.put(f"/api/uploads/{uid}/files/case118.m", content=CASE118.read_bytes())
    r = client.post(f"/api/uploads/{uid}/import").json()
    assert r["case"]["title"] == "case118" and r["report"]["files"] == ["case118.m"]
    uid, r = upload(client, {"junk.raw": b"this is not a power-flow case\n1 2 3\n"})
    uploads.append(uid)
    assert r.status_code == 422 and "junk.raw could not be read as PSS/E RAW" in r.json()["detail"]


def _fresh_load(cid):
    """Load the upload as a process that never saw it does (an N-1 pool worker, or the API after a restart)."""
    from chatlmp.cases import forget, load_case

    forget(cid)
    return load_case(cid)


def test_a_rejected_cost_file_is_not_kept(client, uploads):
    """A cost file that fails to parse gets 422 and leaves nothing behind: the upload re-imports and loads fresh."""
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    r = client.put(f"/api/sessions/{sid}/costs/costs.csv", content=b"bus,id,cost\nG1,1,10\n")
    assert r.status_code == 422, r.text
    from chatlmp.cases.uploads import upload_path

    assert [p.name for p in (upload_path(uid) / "files").iterdir()] == ["case118.m"]
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200
    assert _fresh_load(cid).nb == 118


def test_a_matpower_cost_file_on_a_matpower_upload_survives_a_fresh_load(client, uploads):
    """Load costs… with a `.m` on a MATPOWER upload (the documented flow): the costs are kept with the upload as
    costs, never as a second network model, so a fresh process still loads the case, with the uploaded costs."""
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    r = client.put(f"/api/sessions/{sid}/costs/new_costs.m", content=CASE118.read_bytes())
    assert r.status_code == 200, r.text
    assert r.json()["cost_model"] == "uploaded"
    case = _fresh_load(cid)
    assert case.nb == 118 and case.meta["costs"] == "uploaded"
    s2 = client.post("/api/sessions", json={"case": cid})
    assert s2.status_code == 200 and s2.json()["state"]["cost_model"] == "uploaded"


def test_a_cost_file_named_like_the_network_file_never_replaces_it(client, uploads):
    _need(CASE118)
    model = CASE118.read_bytes()
    uid, r = upload(client, {"case118.m": model})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    r = client.put(f"/api/sessions/{sid}/costs/case118.m", content=b"function mpc = x\n")
    assert r.status_code == 422, r.text
    from chatlmp.cases.uploads import upload_path

    assert (upload_path(uid) / "files" / "case118.m").read_bytes() == model
    assert "/" not in r.json()["detail"], r.json()["detail"]  # no server paths in the message
    r = client.put(f"/api/sessions/{sid}/costs/case118.m", content=model)
    assert r.status_code == 200, r.text
    assert (upload_path(uid) / "files" / "case118.m").read_bytes() == model
    assert _fresh_load(cid).nb == 118


def test_a_failed_reimport_keeps_the_open_sessions_and_lists_the_case_as_unavailable(client, uploads):
    """Re-importing files that no longer build a model: 422, the open session keeps working, the case lists as
    unavailable with the reason, and opening it is a 4xx with the reason, not a 500."""
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    assert client.put(f"/api/uploads/{uid}/files/other.m", content=CASE118.read_bytes()).status_code == 200
    r = client.post(f"/api/uploads/{uid}/import")
    assert r.status_code == 422 and "more than one MATPOWER file" in r.json()["detail"]
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200
    assert client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).status_code == 200
    snap = client.post(f"/api/sessions/{sid}/snapshot", json={})  # no snapshot of a case no new process can open
    assert snap.status_code == 409 and "no longer build" in snap.json()["detail"], snap.text
    row = {c["id"]: c for c in client.get("/api/cases").json()["cases"]}[cid]
    assert not row["available"] and "more than one MATPOWER file" in row["reason"]
    r = client.post("/api/sessions", json={"case": cid})
    assert 400 <= r.status_code < 500 and "more than one MATPOWER file" in r.json()["detail"], r.text
    assert client.get(f"/api/uploads/{uid}").json()["imported"] is False


def test_a_process_that_loaded_an_upload_before_its_reimport_loads_the_new_model(client, uploads):
    """N-1 pool workers cache each case they load. After an upload is re-imported (in the API process) with other
    files, a worker that still holds the old model must load the new one, not reuse its cache."""
    from chatlmp import cases
    from chatlmp.engine import parallel

    _need(CASE118)
    case300 = CASES_DIR / "ieee300" / "case300.m"
    _need(case300)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    cid = r.json()["case"]["id"]
    patch = {"edits": [{"op": "branch_rating", "branch": 0, "mva": 99.0}]}
    held = cases.load_case(cid), cases.load_view(cid)  # what a worker holds
    assert parallel._patched(cases.load_case(cid), patch).nb == 118
    from chatlmp.cases.uploads import upload_path

    (upload_path(uid) / "files" / "case118.m").unlink()
    assert client.put(f"/api/uploads/{uid}/files/case300.m", content=case300.read_bytes()).status_code == 200
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200
    cases._LOADED[cid], cases._VIEWS[cid] = held  # this process now stands for a worker that never saw the import
    assert cases.load_case(cid).nb == 300
    assert cases.load_view(cid).case.nb == 300
    assert parallel._patched(cases.load_case(cid), patch).nb == 300


def test_an_oversized_body_is_refused_as_it_streams_and_keeps_the_earlier_file(client, uploads, monkeypatch):
    """A file over the size cap is refused (413) while it arrives, not after the whole body is held in memory, for a
    model file and for Load costs…; a refused file never replaces the one of its name already in the upload."""
    import asyncio

    import httpx

    from chatlmp.cases import uploads as U

    _need(CASE118)
    model = CASE118.read_bytes()
    uid, r = upload(client, {"case118.m": model})
    uploads.append(uid)
    sid = client.post("/api/sessions", json={"case": r.json()["case"]["id"]}).json()["network"]["session"]
    monkeypatch.setattr(U, "MAX_FILE_BYTES", 64 << 10)
    sent = []

    async def body():
        for _ in range(1000):  # 4 MB in 4 KB chunks
            sent.append(1)
            yield b"x" * 4096

    async def put(url):
        sent.clear()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as ac:
            return await ac.put(url, content=body())

    for url in (f"/api/uploads/{uid}/files/case118.m", f"/api/sessions/{sid}/costs/costs.csv"):
        r = asyncio.run(put(url))
        assert r.status_code == 413 and "larger than" in r.json()["detail"], r.text
        assert len(sent) < 100, f"{url}: the server read {len(sent)} of 1000 chunks before refusing"
    assert (U.upload_path(uid) / "files" / "case118.m").read_bytes() == model
    assert not [p.name for p in U.upload_path(uid).iterdir() if p.name.startswith(".")]  # no partial file left
    assert not [p.name for p in U.uploads_dir().iterdir() if p.name.startswith(".costs-")]


def test_a_bad_file_can_be_removed_and_the_upload_imported_again(client, uploads):
    """A failed import is recoverable without deleting the upload: DELETE the file that broke it, import again. A
    first import (two MATPOWER files) and a re-import of a good upload (a file that is not a model) both recover."""
    from chatlmp.cases.uploads import upload_path

    _need(CASE118)
    uid, r = upload(client, {"a.m": CASE118.read_bytes(), "b.m": CASE118.read_bytes()})
    uploads.append(uid)
    assert r.status_code == 422, r.text
    r = client.delete(f"/api/uploads/{uid}/files/b.m")
    assert r.status_code == 200 and r.json() == {"deleted": "b.m", "files": ["a.m"]}, r.text
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200

    cid = f"upload-{uid}"
    assert client.put(f"/api/uploads/{uid}/files/extra.raw", content=b"garbage\n").status_code == 200
    assert client.post(f"/api/uploads/{uid}/import").status_code == 422
    assert client.delete(f"/api/uploads/{uid}/files/extra.raw").status_code == 200
    assert client.get(f"/api/uploads/{uid}").json()["files"] == ["a.m"]
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200
    row = {c["id"]: c for c in client.get("/api/cases").json()["cases"]}[cid]
    assert row["available"], row
    assert client.post("/api/sessions", json={"case": cid}).status_code == 200
    assert client.delete(f"/api/uploads/{uid}/files/extra.raw").status_code == 404
    assert client.delete(f"/api/uploads/{uid}/files/..%2Fupload.json").status_code == 404
    assert (upload_path(uid) / "upload.json").is_file()


def test_partly_simulated_contingencies_and_interfaces_say_so_in_the_n1_rows(client, uploads):
    """A contingency with actions the studio does not simulate (a load change) runs without them, and an interface
    with a member not in the case is summed over the rest: both reach the N-1 rows marked, with what was left out."""
    con = b"""CONTINGENCY 'MIXED'
 OPEN BRANCH FROM BUS 2 TO BUS 5 CKT 1
 SET BUS 3 LOAD TO 50 MW
END
CONTINGENCY 'PLAIN'
 OPEN BRANCH FROM BUS 1 TO BUS 3 CKT 1
END
END
"""
    mon = b"""INTERFACE 'HALF' 0.001
 MONITOR BRANCH FROM BUS 1 TO BUS 3 CKT 1
 MONITOR BRANCH FROM BUS 7 TO BUS 9 CKT 1
END
END
"""
    uid, r = upload(client, {"v35.raw": (DEMO / "v35_node_breaker.raw").read_bytes(), "v35.con": con, "v35.mon": mon})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    s = client.post("/api/sessions", json={"case": r.json()["case"]["id"], "mode": "ac"}).json()
    sid = s["network"]["session"]
    job = client.post(f"/api/sessions/{sid}/contingency/jobs", json={"source": "imported", "limit": 50}).json()
    for _ in range(600):
        job = client.get(f"/api/sessions/{sid}/contingency/jobs/current?limit=50").json()
        if job["job"]["state"] in ("done", "failed", "cancelled"):
            break
        __import__("time").sleep(0.2)
    assert job["job"]["state"] == "done", job["job"]
    rows = {i["label"]: i for i in job["items"]}
    assert rows["MIXED"]["not_simulated"] == ["SET BUS 3 LOAD TO 50 MW"]
    assert rows["PLAIN"]["not_simulated"] == []
    (itf,) = rows["MIXED"]["ac"]["interfaces"]
    assert itf["name"] == "HALF" and itf["missing"] == ["BRANCH FROM BUS 7 TO BUS 9 CKT 1"]


def test_a_long_file_name_keeps_its_extension():
    from chatlmp.cases.uploads import safe_name

    name = safe_name("x" * 200 + ".raw")
    assert len(name) <= 120 and name.endswith(".raw")
    assert safe_name("short.con") == "short.con"


def test_a_second_network_model_of_another_format_is_reported(tmp_path):
    """RAW wins over CIM when both are uploaded; the CIM file must be named in the report, not dropped silently."""
    from chatlmp.importers.build import build_case

    (tmp_path / "v35.raw").write_bytes((DEMO / "v35_node_breaker.raw").read_bytes())
    (tmp_path / "eq.xml").write_text('<?xml version="1.0"?>\n<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-'
                                     'syntax-ns#" xmlns:cim="http://iec.ch/TC57/CIM100#"></rdf:RDF>\n')
    case, rep = build_case("upload-two", "two", [tmp_path / "v35.raw", tmp_path / "eq.xml"], tmp_path / "work")
    assert case.meta["source_format"] == "psse-raw"
    w = {x["key"]: x for x in rep.warnings}
    assert "other-network" in w and w["other-network"]["examples"] == ["eq.xml"], rep.warnings


def test_files_changed_after_an_import_take_effect_only_at_the_next_import(client, uploads):
    """Every process that loads an upload (an N-1 pool worker, the CLI, the API after a restart) must load the model
    the last import built, under its stamp: a file removed or added since then changes nothing until it is imported
    again, or a worker would index a different model with the open session's rows."""
    from chatlmp.cases.uploads import read_meta

    files = {"v35.raw": (DEMO / "v35_node_breaker.raw").read_bytes()}
    files.update({p.name: p.read_bytes() for p in sorted((DEMO.parent / "cgmes").glob("tiny_*.xml"))})
    uid, r = upload(client, files)
    uploads.append(uid)
    assert r.status_code == 200, r.text
    cid = r.json()["case"]["id"]
    sid = client.post("/api/sessions", json={"case": cid}).json()["network"]["session"]
    raw = _fresh_load(cid)
    assert raw.meta["source_format"] == "psse-raw"
    stamp = read_meta(uid)["stamp"]
    assert client.delete(f"/api/uploads/{uid}/files/v35.raw").status_code == 200
    assert client.put(f"/api/uploads/{uid}/files/extra.raw", content=b"garbage\n").status_code == 200
    again = _fresh_load(cid)
    assert again.meta["source_format"] == "psse-raw" and (again.nb, again.nl) == (raw.nb, raw.nl)
    assert np.array_equal(again.branch, raw.branch) and read_meta(uid)["stamp"] == stamp
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200
    assert client.delete(f"/api/uploads/{uid}/files/extra.raw").status_code == 200
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200  # now the CIM model is the case
    assert _fresh_load(cid).meta["source_format"] == "cgmes"


def test_file_names_that_differ_only_in_case(client, uploads):
    """On a case-insensitive file system (macOS) `Model.con` and `model.con` are one file: the upload's file list must
    follow the directory, and DELETE must remove only a file the upload holds under exactly that name."""
    from chatlmp.cases.uploads import read_meta, upload_path

    uid = client.post("/api/uploads", json={"title": "case"}).json()["id"]
    uploads.append(uid)
    for name in ("Model.con", "model.con"):
        assert client.put(f"/api/uploads/{uid}/files/{name}", content=name.encode()).status_code == 200
    on_disk = sorted(p.name for p in (upload_path(uid) / "files").iterdir())
    assert read_meta(uid)["files"] == on_disk
    r = client.delete(f"/api/uploads/{uid}/files/MODEL.CON")
    assert r.status_code == 404, r.text
    assert sorted(p.name for p in (upload_path(uid) / "files").iterdir()) == on_disk
    r = client.delete(f"/api/uploads/{uid}/files/{on_disk[0]}")
    assert r.status_code == 200 and r.json()["files"] == on_disk[1:]
    assert read_meta(uid)["files"] == sorted(p.name for p in (upload_path(uid) / "files").iterdir()) == on_disk[1:]


def _identity_here_and_fresh(cid: str, env: dict) -> tuple[dict, dict]:
    """The case fingerprint and run id of `dc` on the upload in this process (the API's, which imported it) and in a
    fresh CLI process that never saw it."""
    import json
    import subprocess
    import sys

    from chatlmp.agent.ops import run_op

    here = run_op("dc", {"case": cid})["provenance"]
    out = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "dc", "--case", cid], capture_output=True,
                         text=True, timeout=300, env=env)
    assert out.returncode == 0, out.stdout[-2000:] + out.stderr[-2000:]
    fresh = json.loads(out.stdout)["provenance"]
    return ({"fingerprint": here["case"]["fingerprint"], "run": here["run"]},
            {"fingerprint": fresh["case"]["fingerprint"], "run": fresh["run"]})


def test_case_m1_an_upload_has_one_identity_in_every_process(client, uploads, env):
    """Case-model M1: the importing API process kept the import's wall-clock `ms` in the case's import report, which
    the fingerprint hashes, so a snapshot or run of an upload made through the API was "made on another build" in
    every other process, and the run cache missed."""
    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    here, fresh = _identity_here_and_fresh(r.json()["case"]["id"], env)
    assert here == fresh


LONG_LIVED = """
import json, sys
from chatlmp.agent.ops import run_op

for line in sys.stdin:  # each line: run dc on the upload again and say what this process sees
    p = run_op("dc", {"case": sys.argv[1]})["provenance"]
    print(json.dumps({"fingerprint": p["case"]["fingerprint"], "run": p["run"]}), flush=True)
"""


def test_case_m1_a_long_lived_process_takes_up_kept_costs(client, uploads, env):
    """Case-model M1, kept costs: a cost file kept with an upload (Load costs…) is part of its model, which every load
    reads as the `uploaded` costs. A long-lived process that loaded the upload before (an MCP server, a pool worker)
    kept its old case and fingerprint, while a fresh process had the new: the kept file is one of the upload's
    `sources()`, so the long-lived process reloads it and agrees with a fresh one."""
    import json
    import subprocess
    import sys

    _need(CASE118)
    uid, r = upload(client, {"case118.m": CASE118.read_bytes()})
    uploads.append(uid)
    assert r.status_code == 200, r.text
    cid = r.json()["case"]["id"]
    long = subprocess.Popen([sys.executable, "-c", LONG_LIVED, cid], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env)
    try:
        long.stdin.write("go\n")
        long.stdin.flush()
        before = json.loads(long.stdout.readline())
        s = client.post("/api/sessions", json={"case": cid}).json()
        buses = s["network"]["buses"]["id"]
        gb = sorted({buses[b] for b in s["network"]["gens"]["bus"]})
        csv = "bus,id,cost\n" + "\n".join(f"{b},1,{10 + k}" for k, b in enumerate(gb))
        r = client.put(f"/api/sessions/{s['network']['session']}/costs/costs.csv", content=csv.encode())
        assert r.status_code == 200, r.text
        long.stdin.write("go\n")
        long.stdin.flush()
        after = json.loads(long.stdout.readline())
    finally:
        long.stdin.close()
        long.wait(60)
    _, fresh = _identity_here_and_fresh(cid, env)
    assert after["fingerprint"] != before["fingerprint"]  # the kept costs changed the model
    assert after == fresh
