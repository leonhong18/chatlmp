"""PyPSA import and export (docs/pypsa.md "Import and export", docs/import.md): networks Chat LMP writes open again
with equal frames; PyPSA's own CSV example opens with an import report and solves under both engines; `pypsa check`
asks both engines the same question; only the PyPSA layer imports PyPSA.

Uploads go to a temporary directory (`cases.uploads.UPLOADS` is pointed there), and agent results to a temporary
agent root, never to the shared data; the tests that fake an engine's answer also keep it out of the run cache.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from chatlmp.agent.ops import get, run_op
from chatlmp.cases import forget, load_network
from chatlmp.cases import uploads as U
from chatlmp.config import CASES_DIR
from chatlmp.pypsa_model import io, pypsa
from chatlmp.pypsa_model.fingerprint import COMPONENTS
from chatlmp.pypsa_model.view import View
from chatlmp.testing.cases import available
from chatlmp.session import Session

ROOT = Path(__file__).resolve().parents[1]
ACDC = ROOT / "tests" / "fixtures" / "pypsa" / "ac-dc-meshed"
STORAGE = ROOT / "tests" / "fixtures" / "pypsa" / "storage-hvdc"
SCIGRID = CASES_DIR / "pypsa-examples" / "scigrid-de"
RAWS = [ROOT / "tests" / "fixtures" / "psse" / "v30_three_winding.raw",
        CASES_DIR / "psse-tests" / "matpower" / "t_psse_case3.raw"]
UPLOAD_META = {"upload", "import_report", "source_label", "source_format", "exported_from", "placement"}


@pytest.fixture(scope="module", autouse=True)
def sandboxed_uploads(tmp_path_factory):
    d = tmp_path_factory.mktemp("uploads")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(U, "UPLOADS", d)
        yield d
    for m in U.list_uploads():
        forget(U.PREFIX + m["id"])


@pytest.fixture
def no_cache_writes(monkeypatch):
    """For tests that fake an engine's answer: the run hash cannot see the fake, so nothing they compute may be stored
    as the answer to the real command."""
    from chatlmp.agent.ops import store

    monkeypatch.setattr(store, "cache_put", lambda *a, **k: None)


def upload(paths: list[Path], title: str = "") -> dict:
    """An upload through the importer the API and `cases import` use: {"case", "report"}."""
    from chatlmp.api.uploads import _import

    uid = U.create(title)
    for p in paths:
        with open(p, "rb") as fh:
            U.add_file(uid, p.name, iter(lambda: fh.read(1 << 20), b""))
    return _import(uid)


def _need(case_id: str) -> None:
    ok, why = available(case_id)
    if not ok:
        pytest.skip(f"{case_id} not available: {why}")


def assert_frames_equal(a, b) -> None:
    """Every component's static frame: same rows, columns, dtypes and values, bit for bit (a table empty on both sides
    is equal whatever its empty index's dtype)."""
    for comp in COMPONENTS:
        if not len(a.c[comp].static) and not len(b.c[comp].static):
            continue
        pd.testing.assert_frame_equal(a.c[comp].static, b.c[comp].static, check_exact=True, obj=comp)


def assert_meta_equal(a, b) -> None:
    """`n.meta["gs"]` alike apart from what names the upload (case id and name, the upload's own records)."""
    ga, gb = a.meta["gs"], b.meta["gs"]
    assert {k: v for k, v in ga.items() if k not in ("case", "meta")} == \
        {k: v for k, v in gb.items() if k not in ("case", "meta")}
    assert {k: v for k, v in ga["case"].items() if k not in ("id", "name")} == \
        {k: v for k, v in gb["case"].items() if k not in ("id", "name")}
    ma = {k: v for k, v in ga["meta"].items() if k not in UPLOAD_META}
    mb = {k: v for k, v in gb["meta"].items() if k not in UPLOAD_META}
    assert ma == mb


def roundtrip(n, tmp_path: Path, name: str):
    """`n` saved as netCDF (and its sidecar), uploaded, and loaded back as the upload's Network."""
    out = tmp_path / "export"
    out.mkdir(exist_ok=True)
    files = io.save(n, out / f"{name}.nc")
    res = upload([Path(files["network"])] + ([Path(files["sidecar"])] if files["sidecar"] else []), name)
    assert res["report"]["format"] == "pypsa", res["report"]
    return res, load_network(res["case"]["id"])


# ---- export -> import: equal frames ---------------------------------------------------------------------------------
@pytest.mark.parametrize("cid", ["ieee118", "texas2k"])
def test_builtin_round_trip(cid, tmp_path):
    _need(cid)
    n = load_network(cid)
    res, m = roundtrip(n, tmp_path, cid)
    assert_frames_equal(n, m)
    assert_meta_equal(n, m)
    assert m.meta["gs"]["case"]["id"] == res["case"]["id"]
    assert m.meta["gs"]["meta"]["exported_from"]["case"] == cid
    a, b = View(n).case, View(m).case
    for t in ("bus", "gen", "branch", "gencost"):
        assert np.array_equal(getattr(a, t), getattr(b, t)), t
    k = Session(cid).solve("dc", engine="kernel")["dc"]
    u = Session(res["case"]["id"]).solve("dc", engine="kernel")["dc"]
    assert np.array_equal(k.pf, u.pf)


@pytest.mark.parametrize("raw", RAWS, ids=[p.name for p in RAWS])
def test_raw_upload_round_trip(raw, tmp_path):
    if not raw.is_file():
        pytest.skip(f"{raw} missing (scripts/fetch_test_models.py psse)")
    first = upload([raw], raw.stem)
    assert first["report"]["format"] == "psse-raw"
    n = load_network(first["case"]["id"])
    _, m = roundtrip(n, tmp_path, raw.stem)
    assert_frames_equal(n, m)
    assert_meta_equal(n, m)
    assert m.meta["gs"]["meta"]["exported_from"]["source_label"] == "PSS/E RAW"


def test_edited_session_round_trip(tmp_path):
    """A session's Network with its edits (ratings and impedances change the Network itself) exports and opens with
    equal frames, and the opened case solves to the session's own numbers."""
    _need("texas2k")
    s = Session("texas2k")
    s.apply({"op": "branch_rating", "branch": 1834, "mva": 700.0})
    s.apply({"op": "branch_impedance", "branch": 1834, "x_scale": 1.5})
    s.apply({"op": "branch_rating", "branch": 12, "mva": 123.0})
    assert s.net is not s.base_net
    res, m = roundtrip(s.net, tmp_path, "texas2k-edited")
    assert_frames_equal(s.net, m)
    u = Session(res["case"]["id"])
    assert np.array_equal(u.case.branch, s.case.branch)
    assert np.array_equal(u.solve("dc", engine="kernel")["dc"].pf, s.solve("dc", engine="kernel")["dc"].pf)


def test_sidecar_round_trip_and_refusal(tmp_path):
    """Metadata too large for the netCDF's attributes travels in the sidecar; a sidecar that does not belong, or a
    missing one, fails the import with a message."""
    from chatlmp.pypsa_model.build import network_from_case
    from test_pypsa_model import tiny

    c = tiny()
    c.meta["route"] = [float(x) for x in range(20000)]  # > 64 KiB of JSON
    n = network_from_case(c)
    res, m = roundtrip(n, tmp_path, "tiny")
    assert_frames_equal(n, m)
    assert m.meta["gs"]["meta"]["route"] == c.meta["route"]
    sc = tmp_path / "export" / f"tiny{io.SIDECAR_SUFFIX}"
    sc.write_bytes(b"\x1f\x8b" + sc.read_bytes()[2:-1] + b"x")
    with pytest.raises(ValueError, match="checksum"):
        upload([tmp_path / "export" / "tiny.nc", sc])
    with pytest.raises(ValueError, match="sidecar"):
        upload([tmp_path / "export" / "tiny.nc"])


def test_csv_folder_of_a_chatlmp_network(tmp_path):
    """A CSV folder keeps the gs_ columns and metadata but not every last bit: it opens as written, says so, and gives
    the same case to 1e-12."""
    _need("ieee118")
    n = load_network("ieee118")
    n.export_to_csv_folder(str(tmp_path / "csv"))
    res = upload(sorted((tmp_path / "csv").iterdir()), "ieee118 csv")
    rep = res["report"]
    assert any("not an exact copy" in w["message"] for w in rep["warnings"])
    assert not any("opened as written" in x for x in rep["notes"])  # it cannot be checked bit for bit
    a, b = View(n).case, View(load_network(res["case"]["id"])).case
    for t in ("bus", "gen", "branch", "gencost"):
        assert np.allclose(getattr(a, t), getattr(b, t), rtol=1e-12, atol=1e-12), t
    assert b.branch_ckt == a.branch_ckt and b.bus_names == a.bus_names


# ---- PyPSA's own example ---------------------------------------------------------------------------------------------
def _acdc_report(rep: dict) -> None:
    assert rep["format"] == "pypsa"
    assert rep["counts"]["buses"] == 6 and rep["counts"]["lines"] == 4 and rep["counts"]["generators"] == 6
    skipped = {(s["record"], s["count"]) for s in rep["skipped"]}
    assert {("snapshot", 9), ("bus", 3), ("Line", 3), ("GlobalConstraint", 1)} <= skipped
    links = next(w for w in rep["warnings"] if w["message"].startswith("Links become"))
    assert links["count"] == 4 and links["examples"][0] == "Norwich Converter"
    assert any("first snapshot" in x for x in rep["notes"])
    assert any("DE, NO, UK" in x for x in rep["notes"])


def test_pypsa_example_csv_folder_opens_and_solves_on_both_engines():
    res = upload(sorted(ACDC.iterdir()), "")
    _acdc_report(res["report"])
    cid = res["case"]["id"]
    assert res["case"]["title"] == "AC-DC-Meshed" and res["case"]["geo"]
    n = load_network(cid)
    assert "London" in n.buses.index and "Norwich DC" not in n.buses.index  # PyPSA's names stay the identities
    assert set(n.loads.index) >= {"DC link:0", "DC link:1", "Norwich Converter:0"}
    s = Session(cid)
    assert s.case.area_names == {1: "DE", 2: "NO", 3: "UK"}
    # the first snapshot's wind availability and loads
    g = n.generators
    assert g.at["Manchester Wind", "p_max_pu"] == pytest.approx(0.930019875)
    assert n.loads.at["London", "p_set"] == pytest.approx(35.7962441027)
    for command in ("dc", "ac", "opf"):
        out = run_op("pypsa.check", {"case": cid, "command": command})
        assert out["agree"], (command, out["agreement"], out["engines"])
        assert all(e["error"] is None for e in out["engines"].values())


def test_pypsa_example_zipped(tmp_path):
    """The folder as one zip (folders inside are flattened): the same import."""
    z = tmp_path / "ac-dc-meshed.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in ACDC.iterdir():
            zf.write(p, f"ac-dc-meshed/{p.name}")
    _acdc_report(upload([z])["report"])


def test_pypsa_example_storage_hvdc():
    """No coordinates (a schematic layout), links and storage units; its units are sized for capacity expansion, so
    the single-period OPF has no feasible dispatch on either engine and `pypsa check` exits with solve_failed."""
    from chatlmp.agent.errors import AgentError

    res = upload(sorted(STORAGE.iterdir()))
    rep = res["report"]
    assert not res["case"]["geo"] and any("schematic" in x for x in rep["notes"])
    assert {w["message"].split(" ")[0] for w in rep["warnings"]} >= {"Links", "Storage"}
    cid = res["case"]["id"]
    for command in ("dc", "ac"):
        assert run_op("pypsa.check", {"case": cid, "command": command})["agree"]
    with pytest.raises(AgentError) as e:
        run_op("pypsa.check", {"case": cid, "command": "opf"})
    assert e.value.code == "solve_failed" and "infeasible" in e.value.message.lower()


def test_pypsa_example_scigrid_de():
    """SciGrid-DE (585 buses, standard line types, 96 transformers, 38 storage units, 24 snapshots), when fetched:
    DC and the OPF agree between the engines; the file carries no dispatch, so AC diverges on both, as it does in
    PyPSA without an LOPF first, and `pypsa check` exits with solve_failed instead of reporting a disagreement."""
    if not (SCIGRID / "buses.csv").is_file():
        pytest.skip("scigrid-de not fetched (uv run python -I scripts/fetch_test_models.py pypsa)")
    res = upload(sorted(p for p in SCIGRID.iterdir() if p.suffix == ".csv"))
    rep = res["report"]
    assert rep["counts"]["buses"] == 585 and rep["counts"]["transformers"] == 96
    assert next(w for w in rep["warnings"] if w["message"].startswith("Storage units"))["count"] == 38
    assert any("standard types" in x for x in rep["notes"])
    cid = res["case"]["id"]
    for command in ("dc", "opf"):
        assert run_op("pypsa.check", {"case": cid, "command": command})["agree"]
    from chatlmp.agent.errors import AgentError

    with pytest.raises(AgentError) as e:  # both engines fail: solve_failed, not "the engines disagree"
        run_op("pypsa.check", {"case": cid, "command": "ac"})
    assert e.value.code == "solve_failed" and "did not converge" in e.value.message


def test_companions_are_reported_not_applied(tmp_path):
    for p in ACDC.iterdir():
        shutil.copy(p, tmp_path / p.name)
    (tmp_path / "notes.txt").write_text("hello")
    shutil.copy(ROOT / "tests" / "fixtures" / "psse" / "sample.con", tmp_path / "sample.con")
    res = upload(sorted(tmp_path.iterdir()))
    files = [s for s in res["report"]["skipped"] if s["record"] == "file"]
    assert {e for s in files for e in s["examples"]} == {"notes.txt", "sample.con"}


# ---- normalising a foreign network: what the view reads is what PyPSA solves ---------------------------------------
def foreign():
    """A small PyPSA network with what the importer converts: a standard line type, a transformer with its tap on
    bus1 and a phase shift, PyPSA's T model, s_max_pu, a link with p_set, a storage unit, a store, a unit with
    sign −1, line conductance, a DC bus, and three snapshots of time series."""
    P = pypsa()
    n = P.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=3, freq="h"))
    n.add("Bus", ["a", "b", "c", "d"], v_nom=[380.0, 380.0, 220.0, 220.0], x=[8.0, 9.0, 9.5, 8.5],
          y=[50.0, 51.0, 51.5, 50.5])
    n.add("Bus", "dc", v_nom=200.0, carrier="DC")
    n.add("Line", "ab", bus0="a", bus1="b", type="Al/St 240/40 4-bundle 380.0", length=80.0, s_nom=1500,
          s_max_pu=0.7)
    n.add("Line", "cd", bus0="c", bus1="d", x=12.0, r=1.5, b=2e-5, g=1e-6, s_nom=600)
    n.add("Transformer", "bc", bus0="b", bus1="c", x=0.12, r=0.004, s_nom=800, tap_ratio=1.03, tap_side=1,
          phase_shift=4.0, model="t")
    n.add("Transformer", "ad", bus0="a", bus1="d", x=0.1, r=0.003, s_nom=600, s_max_pu=0.8)
    n.add("Generator", "g1", bus="a", p_nom=900, control="Slack", marginal_cost=20.0)
    n.add("Generator", "g2", bus="c", p_nom=400, control="PV", marginal_cost=35.0, p_set=150.0)
    n.add("Generator", "w", bus="d", p_nom=300, marginal_cost=0.0, p_max_pu=pd.Series([0.5, 0.6, 0.7], n.snapshots),
          p_set=pd.Series([120.0, 130.0, 140.0], n.snapshots))
    n.add("Generator", "pump", bus="b", p_nom=50, sign=-1, p_set=20.0, marginal_cost=1.0)
    n.add("Load", ["lb", "ld"], bus=["b", "d"], p_set=pd.DataFrame({"lb": [400.0, 410, 420], "ld": [300.0, 310, 320]},
                                                                      index=n.snapshots), q_set=[60.0, 40.0])
    n.add("Link", "hvdc", bus0="a", bus1="d", p_nom=200, p_set=50.0, efficiency=0.97)
    n.add("Link", "conv", bus0="b", bus1="dc", p_nom=100, p_set=10.0)
    n.add("StorageUnit", "bat", bus="c", p_nom=100, p_set=-30.0, marginal_cost=2.0, max_hours=4)
    n.add("Store", "h2", bus="dc", e_nom=10)
    return n


def test_normalize_keeps_what_pypsa_solves(tmp_path):
    """PyPSA's own power flow of the file at its first snapshot equals PyPSA's power flow of the network the importer
    made (types resolved, the transformer turned round, links, storage and the pumped unit as fixed injections), and
    the two engines agree on the imported case."""
    n = foreign()
    ref = n.copy()
    ref.remove("Link", ["conv"])  # its DC end is not imported: compare on the AC side, where it is a load
    ref.add("Load", "conv-as-load", bus="b", p_set=10.0)
    ref.remove("Bus", ["dc"])
    ref.remove("Store", ["h2"])
    ref.lines.at["cd", "g"] = 0.0  # line conductance is dropped on purpose
    ref.pf(snapshots=ref.snapshots[:1])
    n.export_to_netcdf(str(tmp_path / "foreign.nc"))
    res = upload([tmp_path / "foreign.nc"], "foreign")
    rep = res["report"]
    keys = {w["message"].split(" ")[0] for w in rep["warnings"]}
    assert {"Links", "Storage", "transformers", "line", "units"} <= keys, rep["warnings"]
    m = load_network(res["case"]["id"]).copy()
    assert m.transformers.at["bc", "bus0"] == "c" and m.transformers.at["bc", "tap_side"] == 0
    # turned round, not re-tapped: the same ratio and impedance, the phase shift reversed (the power flow below holds it)
    for a in ("tap_ratio", "x", "r"):
        assert m.transformers.at["bc", a] == n.transformers.at["bc", a], a
    assert m.transformers.at["bc", "phase_shift"] == -n.transformers.at["bc", "phase_shift"]
    assert m.transformers.at["bc", "model"] == "pi"
    assert m.lines.at["ab", "type"] == "" and m.lines.at["ab", "x"] > 0
    assert m.lines.at["ab", "s_nom"] == pytest.approx(1050.0) and m.lines.at["ab", "s_max_pu"] == 1.0
    assert m.lines.at["cd", "g"] == 0.0
    assert m.generators.at["bat", "p_min_pu"] == -1.0 and m.generators.at["bat", "p_set"] == -30.0
    assert m.generators.at["pump", "sign"] == 1.0 and m.generators.at["pump", "p_set"] == -20.0
    assert m.loads.at["hvdc:1", "p_set"] == pytest.approx(-0.97 * 50.0)
    assert len(m.snapshots) == 1 and m.loads.at["lb", "p_set"] == 400.0
    m.pf()
    for b in ("a", "b", "c", "d"):
        assert m.buses_t.v_mag_pu.iloc[0][b] == pytest.approx(ref.buses_t.v_mag_pu.iloc[0][b], abs=1e-10)
        assert m.buses_t.v_ang.iloc[0][b] == pytest.approx(ref.buses_t.v_ang.iloc[0][b], abs=1e-10)
    for command in ("dc", "ac", "opf"):
        out = run_op("pypsa.check", {"case": res["case"]["id"], "command": command})
        assert out["agree"], (command, out["agreement"], out["engines"])


# ---- pypsa check ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("command", ["dc", "ac", "opf"])
def test_pypsa_check(command, ieee118):
    from jsonschema import Draft202012Validator

    out = run_op("pypsa.check", {"case": "ieee118", "command": command, "repeats": 2, "no_cache": True})
    Draft202012Validator(get("pypsa.check").output_schema()).validate(json.loads(json.dumps(out)))
    assert out["agree"] and out["mode"] == command
    assert all(r["ok"] and r["max"] <= r["tol"] for r in out["agreement"])
    assert out["timings"]["kernel"]["repeats"] == 2 and out["timings"]["pypsa"]["repeats"] == 2
    assert out["provenance"]["engine"]["compared"] == ["kernel", "pypsa"]
    if command == "ac":
        assert out["sets"]["q_limited"]["same"] and out["sets"]["q_limited"]["kernel"] > 0
    if command == "opf":
        assert out["sets"]["binding"]["same"] and out["sets"]["violated"]["same"]


def test_pypsa_check_reports_a_disagreement(monkeypatch, ieee118, no_cache_writes):
    """A kernel result nudged by 1e-3 MW on one branch is reported, with where."""
    from chatlmp.agent.commands import pypsa as cmd

    real = cmd._solve

    def nudged(s, mode, engine, inp):
        r = real(s, mode, engine, inp)
        if engine == "kernel":
            r.pf = r.pf.copy()
            r.pf[7] += 1e-3
        return r

    monkeypatch.setattr(cmd, "_solve", nudged)
    out = run_op("pypsa.check", {"case": "ieee118", "no_cache": True})
    assert not out["agree"]
    row = next(r for r in out["agreement"] if r["metric"] == "branch_p")
    assert not row["ok"] and row["where"]["branch"] == 7 and row["max"] == pytest.approx(1e-3, rel=1e-6)
    assert out["worst"][0]["branch"] == 7
    monkeypatch.undo()
    assert run_op("pypsa.check", {"case": "ieee118"})["agree"]  # the faked answer was not cached as the real one


def test_pypsa_check_a_non_unique_optimum_is_not_a_disagreement(monkeypatch, ieee118, no_cache_writes):
    """The kernel's dispatch moved between two units at the same objective, prices and sets (what a tie on cost
    does): both dispatches are optimal, so the dispatch row is ok and marked degenerate; at a changed objective it
    is a disagreement."""
    from chatlmp.agent.commands import pypsa as cmd

    real = cmd._solve
    shift = {"obj": 0.0}

    def tied(s, mode, engine, inp):
        r = real(s, mode, engine, inp)
        if engine == "kernel":
            on = np.flatnonzero(r.pg > 10)
            r.pg = r.pg.copy()
            r.pg[on[0]] -= 5.0
            r.pg[on[1]] += 5.0
            r.objective += shift["obj"]
        return r

    monkeypatch.setattr(cmd, "_solve", tied)
    out = run_op("pypsa.check", {"case": "ieee118", "command": "opf", "no_cache": True})
    g = next(r for r in out["agreement"] if r["metric"] == "gen_p")
    assert out["agree"] and g["ok"] and g["degenerate"] and g["max"] == pytest.approx(5.0)
    shift["obj"] = 1.0
    out = run_op("pypsa.check", {"case": "ieee118", "command": "opf", "no_cache": True})
    assert not out["agree"]
    assert not next(r for r in out["agreement"] if r["metric"] == "objective")["ok"]
    monkeypatch.undo()
    real_ = run_op("pypsa.check", {"case": "ieee118", "command": "opf"})
    assert real_["agree"] and not any(r.get("degenerate") for r in real_["agreement"])


# ---- only the PyPSA layer imports PyPSA ----------------------------------------------------------------------------
ALLOWED = ("packages/solver/src/chatlmp/pypsa_model/", "packages/solver/src/chatlmp/importers/pypsa_net.py",
           "packages/agent/src/chatlmp/agent/commands/pypsa.py")


def _pypsa_imports(path: Path) -> list[int]:
    """Lines that import the `pypsa` package (or `pypsa_model.pypsa`, its lazy accessor)."""
    out = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "pypsa" for a in node.names):
            out.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if (node.level == 0 and mod.split(".")[0] == "pypsa") or \
                    (mod.split(".")[-1] == "pypsa_model" and any(a.name == "pypsa" for a in node.names)):
                out.append(node.lineno)
        elif isinstance(node, ast.Call):
            fn = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if fn in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant) \
                    and str(node.args[0].value).split(".")[0] == "pypsa":
                out.append(node.lineno)
    return out


def test_only_the_pypsa_layer_imports_pypsa():
    files = [*ROOT.glob("packages/**/*.py"), *ROOT.glob("frontend/py/**/*.py"), ROOT / "frontend" / "hatch_build.py",
             *ROOT.glob("scripts/**/*.py"), *ROOT.glob("tools/**/*.py")]
    files = [p for p in files if not {".venv", "__pycache__", "node_modules"} & set(p.parts)]
    assert len(files) > 100
    bad = {}
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith(ALLOWED):
            continue
        lines = _pypsa_imports(p)
        if lines:
            bad[rel] = lines
    assert not bad, f"PyPSA is imported outside {ALLOWED}: {bad} (call through pypsa_model instead)"
    assert _pypsa_imports(ROOT / "packages/solver/src/chatlmp/importers/pypsa_net.py")  # the scan does see imports


# ---- round 2 ---------------------------------------------------------------------------------------------------------
def test_cases_export_to_pypsa_round_trip(tmp_path):
    """`cases export --to pypsa` writes the session's Network with its working state (an outage, a unit off, a
    dispatch change, scaled load, a transfer, the other cost model); importing the file gives the same case and the
    same DC solution as the edited session."""
    _need("texas2k")
    from chatlmp.agent.ops import validate
    from chatlmp.agent.target import resolve, session_for

    base = Session("texas2k")
    on = np.flatnonzero(base.state.gen_on)
    other = next(m for m in base.case.meta["cost_models"] if m != base.state.cost_model)
    src, snk = int(base.case.bus[0, 0]), int(base.case.bus[-1, 0])
    edits = ["branch_status branch=1834 on=false", f"gen_status gen={int(on[3])} on=false",
             f"gen_p gen={int(on[5])} mw=10", "load_scale area=1 factor=1.07",
             f"transfer source=bus:{src} sink=bus:{snk} mw=150", f"cost_model model={other}"]
    out = tmp_path / "edited.nc"
    res = run_op("cases.export", {"case": "texas2k", "edits": edits, "to": "pypsa", "path": str(out)})
    assert res["format"] == "pypsa" and Path(res["written"]) == out and out.is_file()
    s = session_for(resolve(validate(get("dc"), {"case": "texas2k", "edits": edits})))
    up = upload([out], "texas2k edited")
    assert up["report"]["format"] == "pypsa" and not up["report"]["warnings"], up["report"]
    u = Session(up["case"]["id"])
    assert np.array_equal(u.state.branch_on, s.state.branch_on) and np.array_equal(u.state.gen_on, s.state.gen_on)
    assert np.allclose(u.state.pg, s.state.pg, atol=1e-9) and np.allclose(u.pd, s.pd, atol=1e-9)
    from chatlmp.model.costs import quadratic_coeffs

    assert u.state.cost_model == other  # the same costs, though a linear row comes back in the quadratic layout
    assert np.allclose(quadratic_coeffs(u.gencost(), u.case.ng), quadratic_coeffs(s.gencost(), s.case.ng), atol=1e-12)
    assert np.allclose(u.solve("dc", engine="kernel")["dc"].pf, s.solve("dc", engine="kernel")["dc"].pf, atol=1e-9)


def test_cases_export_to_pypsa_of_the_case_alone_opens_as_written(tmp_path):
    _need("ieee118")
    out = tmp_path / "ieee118.nc"
    run_op("cases.export", {"case": "ieee118", "to": "pypsa", "path": str(out)})
    up = upload([out])
    assert any("opened as written" in x for x in up["report"]["notes"])
    assert_frames_equal(load_network("ieee118"), load_network(up["case"]["id"]))


LOADER = """
import sys, time
from chatlmp.cases.uploads import UploadProvider
uid, start, k = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
while time.time() < start:
    time.sleep(0.001)
for _ in range(k):
    c = UploadProvider(uid).load()
    print(f"ok {c.nb} {c.nl} {c.ng} {c.bus[:, 2].sum():.3f}", flush=True)
"""


def _concurrent_loads(uid: str, data: Path, procs: int = 4, each: int = 3) -> list[str]:
    """`procs` processes loading one upload at once, `each` times, as N-1 pool workers re-import an upload by id."""
    import time

    env = dict(os.environ, CHATLMP_DATA=str(data), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    start = time.time() + 8.0
    ps = [subprocess.Popen([sys.executable, "-c", LOADER, uid, str(start), str(each)], env=env, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(procs)]
    out = []
    for p in ps:
        o, e = p.communicate(timeout=600)
        assert p.returncode == 0, e[-2000:]
        out += o.split("\n")
    return [x for x in out if x]


@pytest.mark.parametrize("which", ["csv-folder", "zipped-csv", "zipped-raw"])
def test_concurrent_loads_of_one_upload(which, tmp_path, monkeypatch):
    """Every load of an upload reads a finished folder: expansion and the CSV folder are built once, atomically, and
    never deleted under a reader."""
    data = tmp_path / "data"
    (data / "uploads").mkdir(parents=True)
    monkeypatch.setattr(U, "UPLOADS", data / "uploads")
    if which == "zipped-raw":
        files = [tmp_path / "raw.zip"]
        with zipfile.ZipFile(files[0], "w") as zf:
            zf.write(RAWS[0], RAWS[0].name)
    elif which == "zipped-csv":
        files = [tmp_path / "acdc.zip"]
        with zipfile.ZipFile(files[0], "w") as zf:
            for p in ACDC.iterdir():
                zf.write(p, f"ac-dc-meshed/{p.name}")
    else:
        files = sorted(ACDC.iterdir())
    res = upload(files)
    uid = res["case"]["id"][len(U.PREFIX):]
    lines = _concurrent_loads(uid, data)
    assert len(lines) == 12 and len(set(lines)) == 1, lines
    assert lines[0] == f"ok {res['case']['buses']} {res['case']['branches']} {res['case']['generators']} " \
                       f"{res['case']['load_mw']:.3f}"


def _edited_export(tmp_path: Path, which: str) -> Path:
    """IEEE 118 exported, then changed in PyPSA the way a PyPSA user would, and saved again."""
    io.save(load_network("ieee118"), tmp_path / "base.nc")
    n = pypsa().Network()
    n.import_from_netcdf(str(tmp_path / "base.nc"))
    b = list(n.buses.index)
    if which == "link":
        n.add("Link", "hvdc", bus0=b[0], bus1=b[60], p_nom=500, p_set=300.0)
    elif which == "storage":
        n.add("StorageUnit", "bat", bus=b[10], p_nom=300, p_set=250.0, max_hours=4)
    elif which == "smax":
        n.lines["s_max_pu"] = 0.5
        n.lines["s_nom"] = 200.0
        n.lines["s_nom_extendable"] = False
    elif which == "snapshots":
        n.set_snapshots(pd.date_range("2030-01-01", periods=3, freq="h"))
        n.loads_t.p_set = pd.DataFrame({x: [2 * n.loads.at[x, "p_set"]] * 3 for x in n.loads.index}, index=n.snapshots)
    elif which == "newline":
        n.add("Line", "new", bus0=b[0], bus1=b[60], x=5.0, r=0.5, s_nom=300)
    elif which == "newbus":
        n.add("Bus", "spur", v_nom=138.0, x=0.0, y=0.0)
        n.add("Line", "spur-line", bus0=b[0], bus1="spur", x=2.0, r=0.2, s_nom=100)
        n.add("Load", "spur-load", bus="spur", p_set=40.0)
    out = tmp_path / f"{which}.nc"
    n.export_to_netcdf(str(out))
    return out


@pytest.mark.parametrize("which", ["link", "storage", "smax", "snapshots", "newline", "newbus"])
def test_an_export_edited_in_pypsa_is_normalised(which, tmp_path):
    """Only an unchanged export opens as written; one changed in PyPSA goes through the importer's conversions, says
    so, and both engines then solve the same thing."""
    _need("ieee118")
    up = upload([_edited_export(tmp_path, which)], which)
    rep = up["report"]
    assert any("changed since it was exported" in w["message"] for w in rep["warnings"]), rep
    assert not any("opened as written" in x for x in rep["notes"])
    cid = up["case"]["id"]
    n = load_network(cid)
    base = load_network("ieee118")
    load = up["case"]["load_mw"]
    if which == "link":
        assert {"hvdc:0", "hvdc:1"} <= set(n.loads.index) and "hvdc" not in n.links.index
        assert load == pytest.approx(4242.0, abs=1e-6)  # +300 at one end, −300 at the other
    elif which == "storage":
        assert "bat" in n.generators.index and n.generators.at["bat", "p_set"] == 250.0
    elif which == "smax":
        assert (n.lines["s_nom"] == 100.0).all() and (n.lines["s_max_pu"] == 1.0).all()
    elif which == "snapshots":
        assert len(n.snapshots) == 1 and load == pytest.approx(2 * 4242.0)
    elif which in ("newline", "newbus"):
        assert len(n.lines) == len(base.lines) + 1
        assert n.buses["gs_number"].notna().all() and n.buses["gs_number"].is_unique
    assert run_op("pypsa.check", {"case": cid})["agree"]


def test_pypsa_check_a_one_sided_nan_is_a_disagreement(monkeypatch, ieee118, no_cache_writes):
    """A value one engine returns as NaN where the other has a number is a disagreement, reported without NaN in the
    JSON."""
    from chatlmp.agent.commands import pypsa as cmd

    real = cmd._solve

    def one_sided(s, mode, engine, inp):
        r = real(s, mode, engine, inp)
        if engine == "pypsa":
            if mode == "dc":
                r.pf = r.pf.copy()
                r.pf[7] = np.nan
            else:
                r.lmp = r.lmp.copy()
                r.lmp[np.flatnonzero(s.pd > 0)[0]] = np.nan
        return r

    monkeypatch.setattr(cmd, "_solve", one_sided)
    for command, metric in (("dc", "branch_p"), ("opf", "lmp")):
        out = run_op("pypsa.check", {"case": "ieee118", "command": command, "no_cache": True})
        json.dumps(out["agreement"], allow_nan=False)  # the verdict itself carries no NaN
        row = next(r for r in out["agreement"] if r["metric"] == metric)
        assert not out["agree"] and not row["ok"] and row["nonfinite"] == 1, row


@pytest.mark.parametrize("name", ["ieee118.h5", "ieee118.hdf5", "ieee118.xlsx", "ieee118.bin", "notnetcdf.nc"])
def test_only_netcdf_reaches_pypsa(name, tmp_path, monkeypatch):
    """A netCDF is read as netCDF only when it is named .nc and has netCDF's magic; HDF5, Excel and anything else are
    refused before any PyPSA reader runs."""
    _need("ieee118")
    P = pypsa()
    for reader in ("import_from_hdf5", "import_from_excel", "import_from_netcdf", "import_from_csv_folder"):
        monkeypatch.setattr(P.Network, reader, lambda *a, **k: pytest.fail("a PyPSA reader ran"))
    io.save(load_network("ieee118"), tmp_path / "ieee118.nc")
    f = tmp_path / name
    if name == "notnetcdf.nc":
        f.write_text("name,v_nom\na,1\n")
    else:
        shutil.copy(tmp_path / "ieee118.nc", f)
    with pytest.raises(ValueError) as e:
        upload([f])
    msg = str(e.value)
    if name.endswith((".h5", ".hdf5", ".xlsx")):
        assert "netCDF" in msg and "not read" in msg, msg
    elif name == "notnetcdf.nc":
        assert "not a netCDF file" in msg, msg
    else:
        assert "no network model found" in msg, msg
    assert str(U.UPLOADS) not in msg


def test_inflation_is_capped(tmp_path, monkeypatch):
    """A sidecar that inflates past the cap, and a netCDF whose declared sizes pass the caps, are refused before they
    are expanded."""
    import gzip
    import hashlib

    _need("ieee118")
    from chatlmp.importers import pypsa_net
    from chatlmp.pypsa_model import io as nio

    n = load_network("ieee118").copy()
    blob = gzip.compress(b'{"route": "' + b"a" * (8 << 20) + b'"}', compresslevel=9, mtime=0)
    (tmp_path / "bomb.gs.json.gz").write_bytes(blob)
    gs = dict(n.meta["gs"])
    gs["sidecar"] = {"file": "bomb.gs.json.gz", "keys": ["route"], "sha256": hashlib.sha256(blob).hexdigest()}
    n.meta = {**n.meta, "gs": gs}
    n.export_to_netcdf(str(tmp_path / "bomb.nc"))
    monkeypatch.setattr(nio, "SIDECAR_LIMIT", 4 << 20)
    with pytest.raises(ValueError, match="inflates past"):
        upload([tmp_path / "bomb.nc", tmp_path / "bomb.gs.json.gz"])
    io.save(load_network("ieee118"), tmp_path / "ok.nc")
    monkeypatch.setattr(pypsa_net, "DIMENSION_LIMIT", 100)
    with pytest.raises(ValueError, match="declares"):
        upload([tmp_path / "ok.nc"])


def test_parallel_circuits_get_their_own_ids_and_resolve():
    """Branches between the same two buses are circuits 1, 2, … in an imported network, and `from-to-ckt` finds each."""
    n = foreign()
    n.add("Line", "cd2", bus0="d", bus1="c", x=12.0, r=1.5, s_nom=600)
    d = Path(tempfile.mkdtemp(dir=os.environ["CHATLMP_AGENT_DATA"]))
    n.export_to_netcdf(str(d / "par.nc"))
    up = upload([d / "par.nc"])
    m = load_network(up["case"]["id"])
    assert sorted(m.lines.loc[["cd", "cd2"], "gs_ckt"]) == ["1", "2"]
    c = Session(up["case"]["id"]).case
    nums = dict(zip(m.buses.index, m.buses["gs_number"]))
    ref = f"{nums['d']}-{nums['c']}-2"
    out = run_op("dc", {"case": up["case"]["id"], "edits": [f"branch_status branch={ref} on=false"]})
    assert out["command"] == "dc" and c.nl == 5


def test_pypsa_check_both_engines_failing_is_solve_failed(monkeypatch, ieee118, no_cache_writes):
    from chatlmp.agent.commands import pypsa as cmd
    from chatlmp.agent.errors import AgentError

    def fail(s, mode, engine, inp):
        raise ValueError(f"{engine} cannot")

    monkeypatch.setattr(cmd, "_solve", fail)
    with pytest.raises(AgentError) as e:
        run_op("pypsa.check", {"case": "ieee118", "edits": ["load_scale area=1 factor=3"], "no_cache": True})
    assert e.value.code == "solve_failed"
    assert "--case ieee118 --edit 'load_scale area=1 factor=3' --engine kernel" in e.value.fix  # the same target


def test_an_upload_network_is_not_kept_after_forget():
    """The imported Network rides on the loaded case: nothing module-level keeps it."""
    up = upload(sorted(ACDC.iterdir()))
    load_network(up["case"]["id"])
    forget(up["case"]["id"])
    assert not getattr(U, "_NETWORKS", {})


def test_pypsa_files_beside_another_model_are_reported(tmp_path):
    _need("ieee118")
    io.save(load_network("ieee118"), tmp_path / "ieee118.nc")
    res = upload([RAWS[0], tmp_path / "ieee118.nc", ACDC / "buses.csv", ACDC / "lines.csv"])
    assert res["report"]["format"] == "psse-raw"
    skipped = {e for s in res["report"]["skipped"] if s["record"] == "file" for e in s["examples"]}
    assert {"ieee118.nc", "buses.csv", "lines.csv"} <= skipped, res["report"]["skipped"]


# ---- round 3 ---------------------------------------------------------------------------------------------------------
def test_units_added_in_pypsa_cost_something_under_every_model(tmp_path):
    """A unit added in PyPSA to an exported two-model network (PyPSA's example: its own costs and the studio table)
    gets a real cost row under each model, from its own marginal cost, or the fuel table's where it has none; the OPF
    no longer dispatches a 500 $/MWh unit as if it were free, and the report names the units."""
    src = upload(sorted(ACDC.iterdir()))["case"]["id"]
    assert set(Session(src).case.meta["cost_models"]) == {"case", "default"}
    run_op("cases.export", {"case": src, "to": "pypsa", "path": str(tmp_path / "u.nc")})
    n = pypsa().Network()
    n.import_from_netcdf(str(tmp_path / "u.nc"))
    n.add("Generator", "expensive", bus="London", p_nom=300, p_set=0.0, marginal_cost=500.0, carrier="gas")
    n.add("Generator", "no-cost", bus="Frankfurt", p_nom=200, p_set=0.0, carrier="gas")
    n.export_to_netcdf(str(tmp_path / "u-new.nc"))
    up = upload([tmp_path / "u-new.nc"])
    assert any("had no cost under" in x and "expensive" in x for x in up["report"]["notes"]), up["report"]["notes"]
    cid = up["case"]["id"]
    for model in ("case", "default"):
        s = Session(cid)
        s.apply({"op": "cost_model", "model": model})
        names = list(s.view.gen_names)
        g, z = names.index("expensive"), names.index("no-cost")
        rows = s.gencost()
        assert rows[g][0] == 2 and rows[g][5] == 500.0, (model, rows[g])
        assert rows[z][0] == 2 and rows[z][5] > 0, (model, rows[z])
        assert s.opf(engine="kernel").pg[g] == pytest.approx(0.0, abs=1e-6), model


def _nested_zips(path: Path, parts: int, mb: int) -> Path:
    import io as _io

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for k in range(parts):
            buf = _io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as inner:
                inner.writestr(f"part{k}.raw", b"0" * (mb << 20))
            z.writestr(f"inner{k}.zip", buf.getvalue())
    return path


def _newest_upload() -> Path:
    return U.upload_path(U.list_uploads()[0]["id"])


def test_one_zip_budget_per_upload_and_nothing_left_after_a_failed_import(tmp_path, monkeypatch):
    """Three nested zips of 6 MB under an 8 MB cap are refused (one budget for the whole upload, not one per nested
    zip), and the failed import leaves nothing expanded on disk."""
    from chatlmp.importers import build

    monkeypatch.setattr(build, "MAX_ZIP_BYTES", 8 << 20)
    with pytest.raises(ValueError, match="expand to more than 8 MB"):
        upload([_nested_zips(tmp_path / "b.zip", 3, 6)])
    assert not (_newest_upload() / "work").exists()


def test_a_zip_member_larger_than_a_file_may_be_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "MAX_FILE_BYTES", 1 << 20)
    with pytest.raises(ValueError, match="the limit for one file"):
        upload([_nested_zips(tmp_path / "c.zip", 1, 2)])
    assert not (_newest_upload() / "work").exists()


def test_a_zip_with_too_many_members_is_refused(tmp_path, monkeypatch):
    """Empty members cost nothing against the byte budget, so the member count has its own cap (the whole upload's,
    nested zips included)."""
    from chatlmp.importers import build

    monkeypatch.setattr(build, "MAX_ZIP_MEMBERS", 50)
    path = tmp_path / "many.zip"
    with zipfile.ZipFile(path, "w") as z:
        for k in range(51):
            z.writestr(f"f{k}.txt", b"")
    with pytest.raises(ValueError, match="more than 50 files"):
        upload([path])
    assert not (_newest_upload() / "work").exists()


def test_a_real_excel_file_and_a_damaged_netcdf_say_what_they_are(tmp_path):
    """An .xlsx is a zip: it is refused by name, not unzipped; a .nc with netCDF's signature but a damaged body is
    refused as such, without the server's upload path."""
    x = tmp_path / "network.xlsx"
    with zipfile.ZipFile(x, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(ValueError, match="Excel files are not read"):
        upload([x])
    bad = tmp_path / "broken.nc"
    bad.write_bytes(b"\x89HDF\r\n\x1a\n" + b"\x00" * 64 + b"garbage" * 100)
    with pytest.raises(ValueError) as e:
        upload([bad])
    assert "not a readable netCDF file" in str(e.value) and str(U.UPLOADS) not in str(e.value), str(e.value)


@pytest.mark.parametrize("src", ["ac-dc-meshed", "storage-hvdc", "foreign"])
def test_an_imported_pypsa_network_exports_and_opens_as_written(src, tmp_path):
    """A foreign network after import (links as loads, storage as units, types resolved, a transformer turned round)
    exports again, and the export opens as written with equal frames."""
    if src == "foreign":
        foreign().export_to_netcdf(str(tmp_path / "f.nc"))
        cid = upload([tmp_path / "f.nc"])["case"]["id"]
    else:
        cid = upload(sorted((ACDC if src == "ac-dc-meshed" else STORAGE).iterdir()))["case"]["id"]
    from chatlmp.pypsa_model.export import session_network

    out = tmp_path / "again.nc"
    run_op("cases.export", {"case": cid, "to": "pypsa", "path": str(out)})
    up = upload([out])
    assert any("opened as written" in x for x in up["report"]["notes"]), up["report"]["warnings"]
    assert_frames_equal(session_network(Session(cid)), load_network(up["case"]["id"]))  # what was written


# ---- flexible networks (flex-model) ------------------------------------------------------------------------------------
FLEX = ["add_bus name='Pecos West 345' number=90001 kv=345 sub=1858",
        "add_branch name=tie-a from=90001 to=1858 x=0.004 r=0.0004 b=0.06 rate=300",
        "add_branch name=tie-b from=90001 to=1855 x=0.006 r=0.0006 b=0.08 rate=300",
        "add_gen name=my-ccgt bus=90001 pmax=500 pmin=150 p=450 fuel=gas cost=24.5",
        "add_load name=dc-1 bus=1857 pd=120 qd=30",
        "remove branch=1834", "load_scale area=1 factor=1.04"]


def test_structurally_edited_session_exports_and_opens_as_written(tmp_path):
    """A Texas2k session with an added bus, branches, unit and load, a removed branch and scaled load: `cases export
    --to pypsa` writes it, the file opens as written with the frames the session exported, and the opened case solves
    to the session's DC numbers on both engines (the export/import round trip for an edited session)."""
    _need("texas2k")
    from chatlmp.agent.ops import validate
    from chatlmp.agent.target import resolve, session_for

    out = tmp_path / "flex.nc"
    res = run_op("cases.export", {"case": "texas2k", "edits": FLEX, "to": "pypsa", "path": str(out)})
    assert res["buses"] == 2008
    s = session_for(resolve(validate(get("dc"), {"case": "texas2k", "edits": FLEX})))
    up = upload([out], "texas2k flex")
    assert any("opened as written" in x for x in up["report"]["notes"]), up["report"]["warnings"]
    m = load_network(up["case"]["id"])
    assert_frames_equal(io.as_read_back(s.export_network()), m)  # flex's empty tier and source cells come back as ""
    assert {"tie-a", "tie-b"} <= set(m.lines.index) | set(m.transformers.index) and "my-ccgt" in m.generators.index
    u = Session(up["case"]["id"])
    for engine in ("kernel", "pypsa"):
        a, b = u.solve("dc", engine=engine)["dc"], s.solve("dc", engine=engine)["dc"]
        assert np.allclose(a.pf, b.pf, atol=1e-6) and np.allclose(a.pg, b.pg, atol=1e-6), engine
    assert run_op("pypsa.check", {"case": up["case"]["id"]})["agree"]


def test_an_exported_structurally_edited_session_keeps_its_meta_lists_on_their_rows(tmp_path):
    """The export of a session with a branch removed and one added wrote per-element metadata lists that are not
    columns (a case's `branch_path` routes, say) in the case's old row order, and the stamped file opened as written:
    each branch was drawn on its neighbour's route. Edits on such an upload realigned by `gs_row`, which has gaps and
    NaN there, so they misplaced routes again."""
    _need("ieee118")
    import copy

    n = load_network("ieee118").copy()
    n.meta = copy.deepcopy(n.meta)
    names = list(View(n).branch_names)
    route = {str(b): [[k, k]] for k, b in enumerate(names)}  # lists of lists: metadata, never a column
    n.meta["gs"]["meta"]["branch_path"] = [route[str(b)] for b in names]
    io.save(n, tmp_path / "routed.nc")
    base = upload(sorted(tmp_path.glob("routed*")))["case"]["id"]

    def aligned(cid, edits=()):
        v = Session(cid).view if not edits else None
        if edits:
            s = Session(cid)
            for e in edits:
                s.apply(e)
            v = s.view
        got = v.case.meta["branch_path"]
        assert len(got) == len(v.branch_names)
        return {str(b): p for b, p in zip(v.branch_names, got)}

    gone = names[0]
    out = tmp_path / "edited.nc"
    run_op("cases.export", {"case": base, "edits": [f"remove branch={gone}",
                                                    "add_branch name=b1 from=1 to=117 x=0.02"],
                            "to": "pypsa", "path": str(out)})
    up = upload([out])
    assert any("opened as written" in x for x in up["report"]["notes"]), up["report"]["warnings"]
    cid = up["case"]["id"]
    want = {b: p for b, p in route.items() if b != gone} | {"b1": None}
    assert aligned(cid) == want
    second = names[5]  # an edit on the edited upload, whose gs_row has a gap and a NaN
    want.pop(second)
    assert aligned(cid, [{"op": "remove", "branch": second}]) == want
