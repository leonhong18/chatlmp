"""A failed bar is named in `reasons`, the version 4 "Changes" list names `State.hidden`, and a copied anchor vetoes
nothing. Synthetic data only.
"""
from __future__ import annotations

import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

from conftest import sandbox_env

ROOT = Path(__file__).resolve().parents[1]


# ---- a failed bar is named in `reasons` -------------------------------------------------------------------------------
STARVED = """
import json
from dataclasses import replace

import masked_world as W
from chatlmp.agent.ops import run_op

base = W.masked_case


def starved():  # the masked world with its demand tripled: the model is short of supply and prices at the cap
    c = base()
    return replace(c, demand={h: {a: v * 3.0 for a, v in d.items()} for h, d in c.demand.items()})


W.masked_case = starved
print(json.dumps(run_op("markets.backcast", {"market": "fx_masked", "rung": "E2", "variant": "all_on"})))
"""


def _starved_backcast(tmp_path: Path) -> dict:
    """`markets.backcast --rung E2` on the starved masked world, through the op an agent's CLI call reaches, in fresh
    data folders (no stored row of the unstarved world can be read back)."""
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_masked", FX_MARKETS_ROOT=str(tmp_path / "fx"),
                      CHATLMP_DATA=str(tmp_path / "data"), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    for k in ("data", "agent"):
        (tmp_path / k).mkdir()
    p = subprocess.run([sys.executable, "-c", STARVED], capture_output=True, text=True, env=env, timeout=600,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_a_failed_bar_is_named_in_reasons(tmp_path):
    """The guide says of `ok`: "`false`: one failed; `reasons` says which", and `reasons` is read first by an agent
    that cuts the output. Before this test a back-cast whose only fault was a failed bar answered `ok: false`
    with `reasons: []`: the bar's reason sat only in `bars[].reason`. Every failing bar is now in `reasons`, with what
    failed, by how much and against which bar."""
    got = _starved_backcast(tmp_path)
    failed = [b for b in got["bars"] if b["ok"] is False]
    assert got["ok"] is False and failed, got["bars"]
    assert got["reasons"], "ok is false and reasons is empty"
    for b in failed:
        said = [r for r in got["reasons"] if b["reason"] in r]
        assert said, (b, got["reasons"])
        assert f"{b['rung']} {b['metric']}" in said[0] and b["stat"] in said[0] and f"bar {b['le']:g}" in said[0], said
    assert re.search(r"median \d+\.\d+ > bar 2\b", " ".join(got["reasons"])), got["reasons"]


# ---- the positional change of `State.__init__` is listed -----------------------------------------------------------
def test_the_v4_changes_list_names_state_hidden():
    """Since version 3 `nodes.matcher.State` has `hidden` ahead of its private `_ix`, so a caller that
    passed `_ix` by position now passes `hidden`. The version 4 "Changes" list must name it."""
    from chatlmp_markets.nodes.matcher import State

    params = list(inspect.signature(State.__init__).parameters)
    assert params[1:] == ["pos", "graph_at", "hidden", "_ix"], params
    text = (ROOT / "docs" / "interfaces.md").read_text()
    v4 = text[text.index("- **Interface version 4"):text.index("- **Interface version 3")]
    head = v4[:v4.index("  - **Removed or renamed")]
    assert "every new field is trailing" not in head or "State.hidden" in head, head
    entry = " ".join(v4.split())
    assert "State.__init__`" in entry and "`hidden: frozenset = frozenset()`" in entry and "`_ix`" in entry, entry[:600]


# ---- a copied anchor is no veto ------------------------------------------------------------------------------------
def test_a_copied_position_vetoes_no_match():
    """An `Anchor(independent=False)` copies an earlier match, so it is no evidence and no veto. `veto_positions`
    reads `independent` too, and no test failed when that read was removed: a copied high-confidence position 50 km
    from an automatic match would then veto it. The copied anchor vetoes nothing; the same anchor of its own does."""
    from chatlmp_markets.nodes import matcher as M

    copied = M.Anchor("U", "position", -97.5, 31.0, confidence="high", source="copy", independent=False)
    own = M.Anchor("U", "position", -97.5, 31.0, confidence="high", source="eia")
    assert M.veto_positions([copied]) == {} and M.veto_positions([own]) == {"U": (-97.5, 31.0)}
    row = {"U": M.Placement("U", 1, -97.0, 31.0, "match-graph")}  # about 48 km east of the anchors' point
    placed: dict = {}
    assert M.apply(placed, row, ["U"], veto=M.veto_positions([copied])) == 1 and placed["U"].site == 1
    placed = {}
    assert M.apply(placed, row, ["U"], veto=M.veto_positions([own])) == 0 and placed == {}
