"""Results that say pass or fail honestly: the package entry (`backcast.run`) and the real `chatlmp markets backcast`
agree, and neither reads "not checked" or a failed check as a pass. Invented worlds only (`synthetic_backcast`,
`synthetic_fundamental`); every CLI call runs sandboxed (`kit.env`)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import kit
import synthetic_backcast as W
import synthetic_fundamental as Z
from chatlmp_ieso import market
from chatlmp_ieso.backcast import ladder
from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData

DAYS = list(W.DAYS)
D0 = DAYS[0]


def cli(root: Path, tmp: Path, *args: str, **env: str) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "ieso", *args],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300,
                       env=kit.env(root, CHATLMP_AGENT_DATA=str(tmp / "agent"), CHATLMP_DATA=str(tmp / "data"), **env))
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def edit_da_row(path: Path, he: int, loc: str, fn) -> None:
    """Rewrite one row (hour-ending `he`, location `loc`) of a day-ahead energy CSV: fn(lmp, loss, cong) -> the three."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    for i, ln in enumerate(lines[2:], start=2):
        cells = ln.rstrip("\r\n").split(",")
        if cells[0] == str(he) and cells[1] == loc:
            lmp, loss, cong = fn(*(float(c) for c in cells[2:5]))
            lines[i] = f"{he},{loc},{lmp:.2f},{loss:.2f},{cong:.2f}" + ln[len(ln.rstrip("\r\n")):]
            break
    else:
        raise AssertionError(f"no row {he} {loc}")
    path.write_text("".join(lines), encoding="utf-8")


# ---- the harness folds every report's own reasons into its verdict ------------------------------
def test_e0_above_the_cap_fails_in_the_harness_as_in_the_op(tmp_path):
    """A row priced about C$3,050, above the C$2,000 cap, with its identity intact: the bars pass (the identity holds),
    E0's bounds check fails. The harness's verdict is the op's, never `board.ok` alone."""
    root = tmp_path / "files"
    W.write(root)
    loc = W.LOCATIONS[3]
    edit_da_row(root / f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1.csv", 3, loc, lambda l, s, c: (l + 3000, s, c + 3000))
    r = run("E0", IesoData(root), source="da_lmp")
    assert r.board.ok is True  # the identity bar alone cannot see it
    assert r.ok is False and any("bounds" in x for x in r.reasons), r.reasons
    code, out = cli(root, tmp_path, "--rung", "E0", "--start", D0.isoformat(), "--days", "3")
    assert code == 0 and out["ok"] is False and any("bounds" in x for x in out["reasons"])


def test_e1_with_wrong_signed_shadow_prices_fails_in_the_harness(tmp_path):
    """Every DA shadow price posted with the wrong sign: the fit still reproduces congestion (the bars pass), the sign
    test fails, so the pooled harness's verdict fails too."""
    root = tmp_path / "files"
    W.write(root)
    for p in root.glob("PUB_DAConstrShadowPrices_*.xml"):
        t = p.read_text(encoding="utf-8")
        p.write_text(t.replace("<ShadowPrice>-", "<ShadowPrice>"), encoding="utf-8")
    r = run("E1", IesoData(root), source="da_lmp")
    assert r.ok is False and r.reasons, (r.board.ok, r.reasons)
    assert any("sign" in x.lower() for x in r.reasons), r.reasons


def test_an_unscored_day_is_a_reason_of_the_harness(tmp_path):
    root = tmp_path / "files"
    W.write(root)
    (root / f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1.csv").write_text("garbage\n", encoding="utf-8")
    r = run("E0", IesoData(root), source="da_lmp")
    assert r.board.ok is True and r.days == DAYS[1:]
    assert r.ok is False and any("1 of 3 days" in x for x in r.reasons), r.reasons


# ---- a file of the reference row alone tests nothing ---------------------------------------------------
def test_a_file_cut_to_its_reference_row_is_not_scored(tmp_path):
    root = tmp_path / "files"
    W.write(root)
    p = root / f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1.csv"
    lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
    p.write_text("".join(lines[:2] + [ln for ln in lines[2:] if ln.split(",")[1] == W.REFERENCE]), encoding="utf-8")
    code, out = cli(root, tmp_path, "--rung", "E0", "--start", D0.isoformat(), "--days", "1")
    assert code in (0, 4), out
    if code == 0:
        assert out["ok"] is False and out["days_without_data"], out
        assert "besides the reference row" in out["days_without_data"][0]["reason"]
    else:
        assert "besides the reference row" in out["error"]["message"]
    r = run("E0", IesoData(root), source="da_lmp", days=[D0])
    assert r.ok is False and "besides the reference row" in r.without[D0]


def test_the_backcast_op_says_a_cut_at_a_later_location_boundary_is_not_detected(tmp_path):
    """What a single file cannot show (a cut after the reference row and some locations) is said in the result."""
    root = tmp_path / "files"
    W.write(root)
    code, out = cli(root, tmp_path, "--rung", "E0", "--start", D0.isoformat(), "--days", "1")
    assert code == 0 and any("later location boundary" in x for x in out["market_notes"]), out["market_notes"]


# ---- the one-energy-price check is not claimed as evidence ---------------------------------------------
def test_the_ladder_does_not_claim_the_copied_reference_price_as_a_check(table):
    e0 = {r.id: r for r in market.build(D0, table).ladder}["E0"]
    assert "; one PRef per hour across all locations;" not in e0.metric  # no longer a separate claim
    assert "by construction" in e0.metric


def test_the_identity_is_what_tests_the_spread_of_lmp_less_loss_and_congestion(tmp_path):
    """Raising one non-reference loss by C$1 moves LMP − loss − congestion off the hour's value: the identity (against
    the reference row) catches it; the energy check, on a column copied from that row, cannot."""
    root = tmp_path / "files"
    W.write(root)
    edit_da_row(root / f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1.csv", 5, W.LOCATIONS[4], lambda l, s, c: (l, s + 1, c))
    rep = run("E0", IesoData(root), source="da_lmp", days=[D0]).reports[0]
    assert rep.identity.failures == 1 and rep.energy.failures == 0


def test_the_backcast_op_tells_an_agent_the_energy_check_holds_by_construction(tmp_path):
    root = tmp_path / "files"
    W.write(root)
    code, out = cli(root, tmp_path, "--rung", "E0", "--start", D0.isoformat(), "--days", "1")
    assert code == 0
    assert any("by construction" in x and "identity" in x for x in out["market_notes"]), out["market_notes"]


# ---- a quiet day is no evidence; report-only is a switch, not a bar that cannot fail --------------
def test_e1_report_only_losses_is_the_shared_switch_not_an_unfailable_bar(table):
    e1 = {r.id: r for r in market.build(D0, table).ladder}["E1"]
    assert tuple(e1.config["report_only"]) == ("losses",)
    assert "loss_median" not in e1.config and "loss_p99" not in e1.config  # no 1e9 bar left


def test_e1_on_a_day_nothing_binds_is_not_a_pass(tmp_path):
    """No constraint binds: held-out congestion is zero against zero. The congestion check has nothing to test and
    IESO's bar, whose
    min_n counts congested held-out observations, cannot pass on none."""
    root = tmp_path / "files"
    quiet = W.World()
    for k in list(quiet.mu):
        quiet.mu[k] = 0.0
    W.write(root, quiet)
    code, out = cli(root, tmp_path, "--rung", "E1", "--start", D0.isoformat(), "--days", "1")
    # the shared check had nothing to test; IESO's bar (min_n congested held-out observations) then fails the day
    assert code == 0 and out["ok"] is False, out
    assert any(b["metric"] == "congestion_heldout" and not b["ok"] and "fewer than" in b["reason"] for b in out["bars"]), out
    r = run("E1", IesoData(root), source="da_lmp", days=[D0])
    assert r.ok is False and any("congestion_heldout" in x and "fewer than" in x for x in r.reasons), r.reasons


# ---- E2's result says what was scored ---------------------------------------------------------
@pytest.fixture
def e2_world(tmp_path):
    Z.write(tmp_path / "files", tmp_path / "inputs")
    return tmp_path


def test_e2_with_nothing_scored_is_not_ok_and_says_why(e2_world, tmp_path):
    d = IesoData(e2_world / "files", fundamental=e2_world / "inputs", results=tmp_path / "results")
    early = Z.DAYS[0].replace(day=1)
    r = run("E2", d, days=[early])
    assert r.ok is False and r.board.stat("E2", "lambda:ONT") is None
    assert r.without[early] and any("nothing scored" in x for x in r.reasons)


def test_e2_moved_window_names_the_days_own_reason(e2_world, tmp_path):
    """--start before the hour model's first day: the op moves the window and now says why, in IESO's words."""
    start = Z.DAYS[0].replace(day=1)
    code, out = cli(e2_world / "files", tmp_path, "--rung", "E2", "--start", start.isoformat(), "--days", "8",
                    CHATLMP_IESO_FUNDAMENTAL=str(e2_world / "inputs"))
    assert code == 0, out
    note = next(x for x in out["notes"] if x.startswith(f"from {start}"))
    assert "no day-ahead reference price" in note, note


def test_e2_says_how_many_hours_the_model_priced_at_the_cap(e2_world, tmp_path):
    """A model short of supply prices at the cap; its median can still read inside target. Each row says whether it
    sat at the cap, the op notes how many, and the harness reports the share beside the median."""
    stack = e2_world / "inputs" / "stack.csv"
    stack.write_text(stack.read_text(encoding="utf-8").replace("PK,GAS,0.2", "PK,GAS,0.0").replace("CC2,GAS,0.3", "CC2,GAS,0.0"),
                     encoding="utf-8")
    d = IesoData(e2_world / "files", fundamental=e2_world / "inputs", results=tmp_path / "results")
    r = run("E2", d, days=[Z.DAYS[0]])
    rows = r.reports[0]
    k = int(rows["at_cap:ONT"].sum())
    assert k > 0
    detail = r.report_only_detail["lambda:ONT"]
    assert detail["at_cap"] == k and detail["hours"] == 24 and detail["mae"] is not None
    assert any("at the price cap" in x for x in r.notes)
    code, out = cli(e2_world / "files", tmp_path, "--rung", "E2", "--start", Z.DAYS[0].isoformat(), "--days", "1",
                    CHATLMP_IESO_FUNDAMENTAL=str(e2_world / "inputs"))
    assert code == 0 and any("price cap" in x for x in out["notes"]), out["notes"]


def test_e0_ladder_states_interval_minutes_per_source(table):
    from chatlmp_markets.backcast.e0 import source_entries

    e0 = {r.id: r for r in market.build(D0, table).ladder}["E0"]
    minutes = {s["source"]: s["interval_minutes"] for s in source_entries(e0)}
    assert minutes == {"da_lmp": 60, "rt_lmp": 5, "da_intertie_lmp": 60}
    assert ladder.HARD["E1"]["congestion_heldout"]["min_n"] >= 1
