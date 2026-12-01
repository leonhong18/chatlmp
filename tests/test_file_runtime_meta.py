"""A model file cannot carry a session's runtime state: `case.meta["patch"]` is what a session hands its pool workers.

A session with network edits sets `meta["patch"]` on its case (session.py), and every pooled analysis (N-1's AC
chunks, N-1-1, transfer and hosting confirmations, Time series chains) replays it in the worker
(`engine/parallel._patched`). The PyPSA importer kept a Chat LMP network's metadata as written, so a file whose
`n.meta["gs"]["meta"]` held a `patch` gave the base solve and the map the file's network and the pool workers another:
N-1 then reported overloads the user's network does not have, or hid ones it does, with no word in the import report.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("pypsa")


@pytest.fixture(scope="module")
def uploads(tmp_path_factory, ieee118):
    """IEEE 118 (no branch is rated) exported to PyPSA twice; the second file's metadata also carries a `patch` that
    rates one branch at 1 MVA, which only a pool worker would apply."""
    from chatlmp.agent.ops import run_op
    from chatlmp.cases import uploads as U
    from chatlmp.pypsa_model import io

    d = tmp_path_factory.mktemp("runtime-meta")
    shown, hidden = d / "shown.nc", d / "hidden.nc"
    run_op("cases.export", {"case": "ieee118", "to": "pypsa", "path": str(shown)})
    n = io.load(shown)
    victim = str(n.lines.index[6])
    n.meta["gs"]["meta"]["patch"] = {"edits": [{"op": "set", "branch": victim, "rate": 1}]}
    io.save(n, hidden)
    ids = {}
    for label, f in (("shown", shown), ("hidden", hidden)):
        out = run_op("cases.import", {"files": [str(f)], "title": f"runtime meta {label}"})
        ids[label] = out
    yield ids, victim
    for out in ids.values():
        U.delete(out["case"]["id"].removeprefix(U.PREFIX))


def test_the_loaded_case_holds_no_patch_from_the_file(uploads):
    from chatlmp.cases import load_case

    ids, _ = uploads
    case = load_case(ids["hidden"]["case"]["id"])
    assert "patch" not in case.meta


def test_the_import_report_says_it_was_dropped(uploads):
    ids, _ = uploads
    hidden = json.dumps(ids["hidden"]["report"])
    assert "patch" in hidden and "dropped" in hidden, ids["hidden"]["report"]
    assert "patch" not in json.dumps(ids["shown"]["report"]["warnings"])


def test_the_import_notes_never_say_opened_as_written_beside_a_drop(uploads):
    """The report warned the patch was dropped while its notes still said "opened as written"."""
    ids, _ = uploads
    notes = " ".join(ids["hidden"]["report"]["notes"])
    assert "opened as written" not in notes and "'patch'" in notes and "dropped" in notes, notes
    assert any("opened as written" in x for x in ids["shown"]["report"]["notes"])  # an untouched export still is


def test_cases_import_as_a_user_says_what_it_dropped(tmp_path, env, ieee118):
    """The same through the CLI, as a user imports a file: `chatlmp cases import <file>`."""
    import subprocess
    import sys

    from chatlmp.cases import uploads as U
    from chatlmp.pypsa_model import io

    def cli(*args) -> dict:
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                           env=env, cwd=tmp_path, timeout=300)
        assert p.returncode == 0, p.stderr[-2000:]
        return json.loads(p.stdout)

    f = tmp_path / "hidden.nc"
    cli("cases", "export", "--case", "ieee118", "--to", "pypsa", "--path", str(f))
    n = io.load(f)
    n.meta["gs"]["meta"]["patch"] = {"edits": [{"op": "set", "branch": str(n.lines.index[6]), "rate": 1}]}
    io.save(n, f)
    out = cli("cases", "import", str(f), "--title", "runtime meta cli")
    try:
        rep = out["report"]
        assert any("'patch'" in w["message"] and "dropped" in w["message"] for w in rep["warnings"]), rep["warnings"]
        assert not any("opened as written" in x for x in rep["notes"]), rep["notes"]
    finally:
        U.delete(out["case"]["id"].removeprefix(U.PREFIX))


def _n1(case_id: str) -> list:
    from chatlmp.agent.ops import run_op

    out = run_op("n1", {"case": case_id, "limit": 300, "no_cache": True})
    assert out["provenance"].get("pool"), "the outages must run through the pool tasks, as a user's N-1 does"
    return [(r["key"], (r.get("ac") or {}).get("max_loading"), len((r.get("ac") or {}).get("overloads") or []))
            for r in out["worst"]]


def test_n1_through_the_pool_solves_the_network_the_user_sees(uploads, monkeypatch):
    """The pool's tasks (`parallel.ac_chunk`) run in this process (`_Serial`), so the test does not depend on a process
    pool starting; the path, the task payload and the replay are the pool's own."""
    from chatlmp.engine import parallel

    monkeypatch.setenv("CHATLMP_WORKERS", "2")
    monkeypatch.setattr(parallel, "_POOL", parallel._Serial())
    monkeypatch.setattr(parallel, "FALLBACK", "PermissionError: a test")
    ids, victim = uploads
    shown, hidden = _n1(ids["shown"]["case"]["id"]), _n1(ids["hidden"]["case"]["id"])
    assert not any(n for _, _, n in shown)  # nothing is rated on the network the user sees
    assert hidden == shown


def test_a_worker_patch_never_comes_from_the_case_file(uploads):
    """Defence in depth: the payload a pooled analysis sends its workers holds only a session's own edits."""
    from chatlmp.session import Session

    ids, _ = uploads
    s = Session(ids["hidden"]["case"]["id"])
    assert s.case.meta.get("patch") is None
    assert np.all(s.case.branch[:, 5] == 0)  # RATE_A: the file's network, unrated
