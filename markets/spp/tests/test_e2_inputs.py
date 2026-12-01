"""E2 never clears a missing input as zero, re-clears a stored hour when a file or parameter it depends on changes, and
scores its generation for what it is. Each test reproduces one such case through `backcast.run.scoreboard` or `markets backcast`, on a copy of the synthetic world (`tests/variants.py`)."""
from __future__ import annotations

from pathlib import Path

from chatlmp_spp import tables
from chatlmp_spp.backcast import run
from chatlmp_spp.backcast.data import SppData
from chatlmp_spp.commands import facts
from variants import DAY, HE12, W, blank_at_he12, cli_env, day_file, op, rewrite, variant, world  # noqa: F401


def _e2(root: Path):
    b = run.scoreboard("E2", days=[DAY], data=SppData(str(root)))
    return b, b.stat("E2", "lambda:SWPP", stat="n")


def test_a_blank_demand_cell_leaves_the_hour_unscored(world, tmp_path):
    """`_plate_demand` read a blank Cleared Fixed Demand Bid as 0 MW, so the hour cleared at a
    demand a whole area short and was scored as ordinary. It is now a missing input: the hour is not cleared, the reason
    names it, in the package entry and in `markets backcast`."""
    root = variant(world, tmp_path, blank_at_he12("Cleared Fixed Demand Bid"))
    b, n = _e2(root)
    assert n == 23 and b.ok is False, (n, b.reasons)
    assert any("1 of 24 hours have a missing input" in r and "demand:SWPP" in r for r in b.reasons), b.reasons
    body = op(cli_env(root, tmp_path), "markets", "backcast", "--market", "spp", "--rung", "E2", "--start", DAY.isoformat(),
              "--days", "1", "--wait-s", "300")
    assert body["ok"] is False and any("demand:SWPP" in r for r in body["reasons"]), body["reasons"]


def test_a_blank_supply_cell_is_not_published_generation(world, tmp_path):
    """The fit's side: a blank Cleared DR cell made cleared supply Generation + 0, a published
    generation target the inference fitted to. It is now unpublished for that hour."""
    from chatlmp_spp.backcast.e2 import SppE2Source

    root = variant(world, tmp_path, blank_at_he12("Cleared DR"))
    agg = SppE2Source(str(root)).aggregates(DAY)
    row = agg[(agg["hour"] == 12) & (agg["area"] == "SWPP")].iloc[0]
    assert row["generation"] is None or row["generation"] != row["generation"]  # None or NaN, never the partial sum


def test_a_blank_nsi_cell_leaves_the_hour_unscored(world, tmp_path):
    """`fixed = float(nsi or 0.0)`: a blank NSI became a 0 MW fixed schedule and the hour was scored."""
    b, n = _e2(variant(world, tmp_path, blank_at_he12("NSI", "SWPW")))
    assert n == 23 and b.ok is False
    assert any("net interchange:SWPW" in r for r in b.reasons), b.reasons


def test_a_dc_tie_hour_missing_from_the_file_is_not_a_zero_flow(world, tmp_path):
    """`_net_ew(day).get(hour, 0.0)`: a tie file without hour 12's rows cleared that hour with the West DC Ties at
    0 MW. Now the hour has no tie flow and is not cleared; a tie row missing beside its pair is treated the same."""
    def edit(root: Path):
        assert rewrite(day_file(root, "DA-DC-TIEFLOW-{d}.csv"), lambda h, r: None if r[1] == W.us(HE12) else r) == 4
    b, n = _e2(variant(world, tmp_path, edit))
    assert n == 23 and b.ok is False and any("dc ties" in r for r in b.reasons), b.reasons

    def one_row(root: Path):  # STEGALL's EW row of hour 12 only
        assert rewrite(day_file(root, "DA-DC-TIEFLOW-{d}.csv"),
                       lambda h, r: None if (r[0], r[1], r[4]) == ("STEGALL", W.us(HE12), "EW") else r) == 1
    b, n = _e2(variant(world, tmp_path / "one", one_row))
    assert n == 23 and any("dc ties" in r for r in b.reasons), b.reasons


def test_e2_names_a_missing_constraint_file_and_never_calls_the_hours_uncongested(world, tmp_path):
    """The other half: with no constraint file every hour was classed uncongested and scored. Now every hour of
    that day is a missing input, named in the reasons, in the default window as well as an asked one, and through the op
    (the day is never dropped from the window without a trace)."""
    root = variant(world, tmp_path, lambda r: day_file(r, "DA-BC-{d}0100.csv").unlink())
    for days in ([DAY], None):
        b = run.scoreboard("E2", days=days, data=SppData(str(root)))
        assert b.ok is False and any("24 of" in r and "binding constraints" in r for r in b.reasons), (days, b.reasons)
    assert run.scoreboard("E2", days=[DAY], data=SppData(str(root))).stat("E2", "lambda:SWPP", stat="n") is None
    body = op(cli_env(root, tmp_path), "markets", "backcast", "--market", "spp", "--rung", "E2", "--days", "5",
              "--wait-s", "300")
    assert body["ok"] is False and any("binding constraints" in r for r in body["reasons"]), body["reasons"]


def test_stored_e2_hours_are_reclassed_when_the_constraint_file_changes(world, tmp_path):
    """`inputs_key` hashed offers, clearing, ties and fleet, while `hour()` reads the constraints for the hour
    class, so a corrected constraint file left every stored hour's class as it was. Here hour 12's first constraint is
    corrected to the $1,500 VRL after a first run: without forcing, the stored hours are re-cleared and hour 12 is a
    scarcity hour. A changed M2M list changes the day's stamp too."""
    root = variant(world, tmp_path)
    before, _ = _e2(root)
    assert before.stat("E2", "lambda:SWPP", "scarcity", "n") == 1  # the world's own VRL hour

    def vrl(h, r):
        if r[h.index("GMTIntervalEnd")] == W.us(HE12) and r[h.index("Constraint Name")] == W.CONSTRAINTS[0]:
            r[h.index("Shadow Price")] = "-1500.0000"
        return r
    assert rewrite(day_file(root, "DA-BC-{d}0100.csv"), vrl) == 1
    after, _ = _e2(root)
    assert after.stat("E2", "lambda:SWPP", "scarcity", "n") == 2

    model = SppData(str(root)).hour_model()
    stamp = model.stamp(model.default_variant, DAY)
    rewrite(day_file(root, "M2M-Current-Flowgate-List-{d}.csv"), lambda h, r: [*r[:1], "RENAMED_FG", *r[2:]])
    assert SppData(str(root)).hour_model().stamp(model.default_variant, DAY) != stamp


def test_the_e2_stamp_covers_the_parameter_tables_and_every_module_it_imports(world):
    """The stamp hashed three hand-listed SPP files (`e2.py`, `data.py`, `ladder.py`) and none of
    `params/*.csv`, so a corrected parameter or adapter served stale stored scores under an unchanged stamp. The shared
    stamp now derives both; SPP lists nothing by hand, and this holds that every table and the modules an hour reaches
    are in it."""
    model = SppData(str(world.root)).hour_model()
    assert model.source.engine_sources() == {}
    covered = {Path(p).resolve() for p in model.engine_sources().values()}
    pkg = Path(tables.__file__).resolve().parent
    assert {p.resolve() for p in tables.PARAMS.glob("*.csv")} <= covered
    for mod in ("backcast/e2.py", "backcast/data.py", "backcast/ladder.py", "data/clearing.py", "data/interchange.py",
                "data/offers.py", "data/constraints.py", "data/_read.py", "rules/vrl.py", "market.py", "tables.py"):
        assert (pkg / mod).resolve() in covered, mod


def test_e2_reads_link_limits_on_the_cpt_operating_day(world, monkeypatch):
    """The hour model must resolve the West DC Ties' limits on the Central operating day: with base UTC an evening hour
    (HE19 onward, past midnight UTC) would read the next day's rows. SPP's rows are Central days."""
    from chatlmp_spp.backcast import e2

    seen = []
    real = e2.links_from_market
    monkeypatch.setattr(e2, "links_from_market", lambda m, t, at, base: seen.append(base) or real(m, t, at, base))
    e2.SppE2Source(str(world.root)).hour(DAY, 20)
    assert seen == ["CPT"], seen


def test_generation_is_scored_as_a_balance_check(world, tmp_path):
    """The plate's demand and fixed interchange are the published row's, so its cleared generation is published
    demand plus net interchange whatever the commitment: `generation:<area>` could not detect a commitment error, yet
    read as one. It is scored as `balance:generation:<area>`, and the op's notes say what it measures.

    Since the shared package's interface 4, the hour model names it (`balance_metrics`) and `SppData.scored` keeps the
    shared names, so `markets backcast` labels it with the shared `balance:` note (the adoption guide, section
    chatlmp-spp, step 2), and the package entry labels it the same way; nothing a user reads changes."""
    data = SppData(str(world.root))
    scored = data.scored("E2")
    assert scored["generation:SWPP"] == ("generation:SWPP", "pub:generation:SWPP")
    assert not any(k.startswith("balance:") for k in scored)
    model = data.hour_model()
    assert all(model.balance_metrics(v) == ("generation:*",) for v in model.variants)
    assert facts.BALANCE_NOTE in facts.notes_for("markets.backcast")
    body = op(cli_env(world.root, tmp_path), "markets", "backcast", "--market", "spp", "--rung", "E2", "--start",
              DAY.isoformat(), "--days", "1", "--wait-s", "300")
    metrics = {s["metric"] for s in body["scores"]}
    assert {"balance:generation:SWPP", "balance:generation:SWPW"} <= metrics
    assert not any(m.startswith(("generation:", "fitted:generation:")) for m in metrics), metrics
    assert any(n.startswith("balance: generation:SWPP, generation:SWPW are scored as balance:") for n in body["notes"]), \
        body["notes"]
    entry = set(run.scoreboard("E2", days=[DAY], data=data).table["metric"])
    assert {m for m in metrics if not m.startswith("aggregate:")} <= entry | {"lambda:pool"}, metrics - entry
