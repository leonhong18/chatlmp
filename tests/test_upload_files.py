"""Upload files on disk (cases/uploads.py, api/uploads.py, importers/build.py): names that stay apart, a report that
survives a torn write, nested zips that cannot collide with a member, errors without the data folder's path, and a
cost file on a PyPSA upload that says it is not kept. Each test deletes the uploads it made."""
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from chatlmp import config
from chatlmp.api.app import app
from chatlmp.cases import uploads as U
from chatlmp.config import CASES_DIR

CASE118 = CASES_DIR / "ieee118" / "case118.m"


@pytest.fixture(scope="module")
def client():
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def made(client):
    uids = []
    yield uids
    for uid in uids:
        client.delete(f"/api/uploads/{uid}")


def _need118():
    if not CASE118.is_file():
        pytest.skip(f"{CASE118.name} missing")


# ---- names -----------------------------------------------------------------------------------------------------
def test_two_names_that_differ_only_in_non_ascii_letters_stay_two_files(client, made):
    _need118()
    uid = client.post("/api/uploads", json={"title": "names"}).json()["id"]
    made.append(uid)
    data = CASE118.read_bytes()
    stored = [client.put(f"/api/uploads/{uid}/files/{n}", content=data).json()["name"] for n in ("站.m", "厂.m")]
    assert stored[0] != stored[1]
    assert sorted(p.name for p in U.files(uid)) == sorted(stored)


@pytest.mark.parametrize("a, b", [("a;b.m", "a$b.m"), (".x.raw", "x.raw"), ("q" * 200 + "1.raw", "q" * 200 + "2.raw")])
def test_names_that_sanitise_alike_stay_apart(a, b):
    """Any character the sanitiser replaces or drops, or a cut, marks the name with a hash of the original, so two
    originals never share a stored name (a file sent again under its own name still replaces itself)."""
    assert U.safe_name(a) != U.safe_name(b)
    assert U.safe_name(a) == U.safe_name(a)


# ---- the import report -----------------------------------------------------------------------------------------
def test_a_torn_report_does_not_break_the_uploads_list(client, made):
    _need118()
    uid = client.post("/api/uploads", json={"title": "torn"}).json()["id"]
    made.append(uid)
    assert client.put(f"/api/uploads/{uid}/files/case118.m", content=CASE118.read_bytes()).status_code == 200
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200
    assert not list(U.upload_path(uid).glob("report.json.*")) and not list(U.upload_path(uid).glob("*.tmp"))
    p = U.upload_path(uid) / "report.json"
    p.write_text(p.read_text()[:40])  # what a crash part-way through a plain write leaves
    r = client.get("/api/uploads")
    assert r.status_code == 200, r.text[:300]
    (row,) = [u for u in r.json()["uploads"] if u["id"] == uid]
    assert row["report"] is None
    assert client.get(f"/api/uploads/{uid}").status_code == 200


# ---- nested zips and paths in errors ------------------------------------------------------------------------
def _zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_a_member_named_like_the_nested_zip_folder_does_not_collide(tmp_path):
    from chatlmp.importers.build import expand

    _need118()
    outer = tmp_path / "model.zip"
    outer.write_bytes(_zip({"z0": b"a plain file", "inner.zip": _zip({"case118.m": CASE118.read_bytes()})}))
    names = sorted(p.name for p in expand([outer], tmp_path / "work"))
    assert names == ["case118.m", "z0"]


def test_an_import_error_names_no_absolute_path(client, made):
    uid = client.post("/api/uploads", json={"title": "bad"}).json()["id"]
    made.append(uid)
    assert client.put(f"/api/uploads/{uid}/files/bad.raw", content=b"0, 100.0, 33\nnot a raw file\n").status_code == 200
    r = client.post(f"/api/uploads/{uid}/import")
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert str(config.DATA) not in detail and str(config.DATA.resolve()) not in detail, detail


# ---- Load costs on a PyPSA upload ---------------------------------------------------------------------------
def test_costs_loaded_on_a_pypsa_upload_say_they_are_not_kept(client, made, tmp_path):
    from chatlmp.agent.ops import run_op
    from chatlmp.api.deps import store

    if not (CASES_DIR / "ieee118").is_dir():
        pytest.skip("ieee118 missing")
    nc = tmp_path / "ieee118.nc"
    run_op("cases.export", {"case": "ieee118", "to": "pypsa", "path": str(nc)})
    uid = client.post("/api/uploads", json={"title": "pypsa costs"}).json()["id"]
    made.append(uid)
    assert client.put(f"/api/uploads/{uid}/files/{nc.name}", content=nc.read_bytes()).status_code == 200
    assert client.post(f"/api/uploads/{uid}/import").status_code == 200
    sid = client.post("/api/sessions", json={"case": f"upload-{uid}"}).json()["network"]["session"]
    s = store.get(sid)
    bus = int(s.case.bus[int(s.case.gen_bus[0]), 0])
    r = client.put(f"/api/sessions/{sid}/costs/costs.csv", content=f"bus,id,cost\n{bus},1,99\n".encode())
    assert r.status_code == 200, r.text[:300]
    assert s.state.cost_model == "uploaded"  # this session has them
    assert U.cost_file(uid) is None  # nothing is kept that a reopened upload would not apply
    notes = [w["message"] for w in r.json()["report"]["warnings"]]
    assert any("not kept" in m and "PyPSA" in m for m in notes), notes
