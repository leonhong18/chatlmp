"""Rules that two separate changes defined in one place: each test holds the single, joined rule where two changes
met without a textual conflict. Synthetic data only.
"""
from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
import pytest

from conftest import SANDBOX, sandbox_env
from test_infer_backcast_registry import STOP_EARLY

FX_ROOT = SANDBOX / "fixture-joined-rules"


def probe(code: str, plugins: str) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(FX_ROOT))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=600,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- the help text with the time handling: what the back-cast window is, said once ------------------------------------
def test_the_backcast_help_and_guide_say_the_joined_window():
    """One change wrote into `markets backcast`'s help that the window is "the first --days days with data from
    --start" and that "a --start before the first is moved to it"; another made the window the --days calendar
    days from --start, never moved, without touching that sentence. The help and the guide now say the joined rule:
    calendar days, each without data listed, and a window with no day with data at all not_found (exit 3). The
    behaviour itself is held by test_time_handling.py and
    test_guides_and_labels.py::test_a_backcast_window_with_no_data_exits_not_found_with_the_range."""
    from chatlmp_markets.commands.guide import guide_path
    from test_guides_and_labels import run

    help_ = " ".join(run("markets", "backcast", "--help")["stdout"].split())
    assert "is moved to it" not in help_ and "first --days days with data" not in help_, help_[:2000]
    assert "the --days calendar days from it" in help_ and "not_found (exit 3)" in help_, help_[:2000]
    guide = " ".join(guide_path().read_text().split())
    assert "With `--start D --days N` the window is the N calendar days from D." in guide
    assert "a back-cast window with no day with data" in guide


# ---- a commitment stopped early with the time handling: one name for two lists in markets.backcast -------------------
def test_a_window_with_a_gap_and_a_commitment_stopped_early_reports_both():
    """In `run_backcast` the time handling keeps the window's calendar days without data in `gaps`, and the engine's
    stopped-early reason read the stopped hours' MIP gaps into a local of the same name, so every E2 window with an hour on a
    commitment stopped early raised `TypeError: 'float' object is not subscriptable` (the gap values were then sorted as
    days). The masked world has one day, 2026-01-05: `--start 2026-01-04 --days 2` holds it and one day without data.
    Both are reported: the day without data, listed, and the stopped commitment's reason with its gap."""
    got = probe(STOP_EARLY + """
import json
from chatlmp.agent.ops import run_op
print(json.dumps(run_op("markets.backcast", {"market": "fx_masked", "rung": "E2", "start": "2026-01-04", "days": 2,
                                             "limit": 7})))
""", "chatlmp_markets.plugin,fx_mkt_masked")
    assert got["days"] == ["2026-01-05"], got
    assert [d["day"] for d in got["days_without_data"]] == ["2026-01-04"], got["days_without_data"]
    said = [r for r in got["reasons"] if "did not solve to optimality" in r]
    assert said and "relative MIP gap up to" in said[0], got["reasons"]
    assert any("1 of 2 days in the window were not scored" in r for r in got["reasons"]), got["reasons"]
    assert got["ok"] is False


# ---- the slicer with the guards: one definition of a run of unassigned buses -----------------------------------------
def test_an_unassigned_run_is_inside_the_market_or_a_ring_by_one_definition():
    """The slicer keeps a gap in the assignment inside the market (`unassigned_inside`, its "groups"),
    and the guards give every other unassigned bus the ring one beyond its run's nearest area
    (`_unassigned_runs`, its "runs"): two computations of the same connected runs. They are one now
    (`unassigned_inside` reads `_unassigned_runs`). On the 6-bus ring with buses 3 and 4 unassigned, branches 3-4 and
    3-5 open: bus 3's run touches only the market (bus 1), so it is a gap and stays, 115 kV under a 230 kV floor; bus
    4's run touches the market (bus 2) and area R (bus 5), so it is the ring one beyond the market and is eliminated.
    The report counts both: 2 unassigned, 1 inside, 1 kept, 1 eliminated with its 50 MW."""
    from chatlmp.model.case import BR_STATUS

    from chatlmp_markets.network.west import slices as S
    from test_network_regressions import _ring

    case, areas = _ring(("M", "M", "M", S.UNASSIGNED, S.UNASSIGNED, "R"))
    case.branch[[5, 6], BR_STATUS] = 0  # rows 5 and 6 join buses 3-4 and 3-5 (0-indexed)
    on = case.branch[:, BR_STATUS] > 0
    pairs = {tuple(sorted((int(f), int(t)))) for f, t in zip(case.f[on], case.t[on])}
    assert (3, 4) not in pairs and (3, 5) not in pairs and {(1, 3), (2, 4), (4, 5)} <= pairs, pairs
    inside = S.unassigned_inside(case, areas, {"M"})
    _, _, un, run, touching = S._unassigned_runs(case, areas)
    assert inside.tolist() == [False, False, False, True, False, False]
    assert touching[int(run[3])] == {"M"} and touching[int(run[4])] == {"M", "R"}
    hops = S.area_hops(S.area_graph(case, areas), {"M"})
    assert S._unassigned_hops(case, areas, hops).tolist() == [0, 0, 0, 1, 1, 0]
    _, rep = S.slice_case(case, areas, S.SliceSpec("t", frozenset({"M"}), (S.Ring(99, 230.0),)), min_eq_b=0.0)
    assert rep["unassigned"] == {"buses": 2, "load_mw": 80.0, "inside_market": 1, "kept": 1, "eliminated": 1,
                                 "eliminated_load_mw": 50.0}, rep["unassigned"]
    assert rep["detailed_buses"] == 3 and rep["ring_buses"] == 0  # the gap bus is neither: it is counted as inside
    assert np.isfinite(rep["exactness"]["max_mw"])
