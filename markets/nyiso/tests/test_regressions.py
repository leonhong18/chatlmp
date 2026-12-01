"""Regression tests: each reproduces a defect the way a user or agent meets it where that is feasible (`backcast.run`'s
command, the `markets.*` ops, the node match's outputs), and otherwise at the closest level, which the docstring names.
Synthetic worlds only (`tests/fixtures/`); nothing reads market data or opens a network connection.
"""
from __future__ import annotations

import datetime as dt

import pytest
from world_helpers import D0, copy, scorer, world  # noqa: F401

from chatlmp_markets.data import SYNTHETIC_FILE


# ---- backcast.run carries the invented-data mark ------------------------------------------------------------
@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_backcast_run_leads_with_the_archives_invented_data_mark(world, tmp_path, monkeypatch, rung):
    """`python -m chatlmp_nyiso.backcast.run` read nothing of the archive's SYNTHETIC file, so it reported the
    test world's invented numbers as plain scores, where `markets.backcast` leads with the warning."""
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "data"))
    _, out = scorer(rung, "--root", str(world.root), "--day", D0.isoformat())
    assert next(iter(out)) == "synthetic", list(out)[:3]
    assert out["synthetic"].startswith("SYNTHETIC: ") and "invented NYISO test world" in out["synthetic"], out["synthetic"]
    assert out["provenance"]["synthetic"] is True


def _matches(pattern: str, metric: str) -> bool:
    return metric.startswith(pattern[:-1]) if pattern.endswith("*") else metric == pattern


def test_the_e2_rung_promises_only_what_e2_scores(world, tmp_path, monkeypatch):
    """The E2 rung said it scores a spinning-reserve MCP MAE, and the model declared `mcp:spin10@NYCA` among
    its scored metrics, but the re-cleared MCP was NaN on every hour: NYISO's masked supply is one aggregate curve
    with no reserve offers, so spinning reserve is held on free headroom and its price is an opportunity cost the
    shared model does not score (chatlmp-markets `backcast/e2.py`, "Reserves"). Every metric the rung, its TERMS and
    the model declare is now one E2 scores on the synthetic world."""
    from chatlmp_nyiso import market
    from chatlmp_nyiso.backcast import ladder as L
    from chatlmp_nyiso.backcast import provider as P
    from chatlmp_nyiso.backcast import run as R

    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "data"))
    rep = R.run("E2", root=world.root, days=[D0])
    scored = {s["metric"] for s in R.summary(rep)["scores"] if s.get("n")}
    rung = next(r for r in market.MARKET.ladder if r.id == "E2")
    assert "MCP" not in rung.metric or any(m.startswith("mcp:") for m in scored), (rung.metric, sorted(scored))
    assert all(any(_matches(p, m) for m in scored) for p in L.TERMS["E2"]["inferred"]), (L.TERMS["E2"], sorted(scored))
    declared = P.NyisoData(world.root).hour_model().scored_metrics()
    rows = rep["rows"]
    never = [m for m in declared if m.startswith("mcp:") and not rows[declared[m][0]].notna().any()]
    assert not never, never


# ---- a real-time constraint row stamped midnight is the day before's last interval ---------------
_RT_CONS = "Time Stamp,Time Zone,Limiting Facility,Facility PTID,Contingency,Constraint Cost($)\n"


def _real_layout_constraints(root, day: dt.date, rows: list[tuple[str, str, float]]) -> None:
    """Day `day`'s real-time constraint file as NYISO writes it: interval ends 00:00 to 23:55 (data/constraints.py),
    `rows` = (wall time on `day`, facility, posted cost)."""
    f = next(p for p in sorted((root / "rt-constraints" / day.isoformat()).iterdir()) if p.is_file())
    f.write_text(_RT_CONS + "".join(f"{day:%m/%d/%Y} {t},EDT,{fac},1990201, BASE CASE,{c:.2f}\n" for t, fac, c in rows))


def test_the_last_real_time_interval_of_a_day_is_read_from_the_next_days_file(world, tmp_path):
    """`constraints(D)` read day D's file as it is, so its 00:00 row (the interval ending at D's
    midnight start: the day before's last) counted for D, and the interval ending at D's own midnight end, which is
    the next file's 00:00 row, was lost: a constraint binding in the last interval of a day read as unconstrained, and
    the monthly path (which keeps each row by its operating day) answered differently."""
    from chatlmp_markets import timeline as tl

    from chatlmp_nyiso.backcast import provider as P

    root = copy(world, tmp_path)
    d1 = D0 + dt.timedelta(days=1)
    _real_layout_constraints(root, D0, [("00:00:00", "FAC_EARLY", -5.0), ("12:00:00", "FAC_NOON", -6.0)])
    _real_layout_constraints(root, d1, [("00:00:00", "FAC_LAST", -7.0), ("08:00:00", "FAC_MORNING", -8.0)])
    data = P.NyisoData(root)
    got = data.constraints(D0, "realtime_gen").frame
    assert {c.split(" / ")[0] for c in got.constraint} == {"FAC_NOON", "FAC_LAST"}, got
    assert all(tl.operating_day(t.to_pydatetime(), "EPT") == D0 for t in got.interval_end)
    nxt = data.constraints(d1, "realtime_gen").frame
    assert set(nxt.constraint.str.split(" / ").str[0]) == {"FAC_MORNING"}, nxt
    # where an agent meets it: the day's constraint list names the last interval's constraint
    from world_helpers import env_for, op
    code, out = op(env_for(tmp_path, root), "markets", "constraints", "--market", "nyiso", "--day", D0.isoformat(),
                   "--source", "realtime_gen")
    assert code == 0, out
    names = {c["constraint"].split(" / ")[0] for c in out["constraints"]}
    assert names == {"FAC_NOON", "FAC_LAST"}, out["constraints"]


def test_a_damaged_next_day_constraint_file_leaves_the_day_readable(world, tmp_path):
    """The next day's file is read only for the day's last interval: when it cannot be read, the day says its last
    interval is unread and is otherwise scored."""
    from world_helpers import the_file

    from chatlmp_nyiso.backcast import archive as arc
    from chatlmp_nyiso.backcast import run as R

    root = copy(world, tmp_path)
    d1 = D0 + dt.timedelta(days=1)
    f = the_file(root, "rt-constraints", d1)
    f.write_text(f.read_text().rstrip("\n").rsplit(",", 1)[0] + "\n")  # the last row cut short
    t = arc.Archive(root).table("rt-constraints", D0)
    assert any(i.kind == "missing" and "cannot be read" in i.detail for i in t.issues), t.issues
    rep = R.run("E1", root=root, days=[D0])
    assert not any(s["source"] == "realtime_gen" for s in rep["skipped"]), rep["skipped"]


def _month_zip(root, day: dt.date, members: dict[dt.date, str]) -> None:
    import zipfile

    d = root / "rt-constraints.month" / day.replace(day=1).isoformat()
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(d / f"{day:%Y%m}01LimitingConstraints_csv.zip", "w") as z:
        for m, text in members.items():
            z.writestr(f"{m:%Y%m%d}LimitingConstraints.csv", text)


def test_a_next_day_only_in_the_month_zip_adds_only_the_midnight_row(world, tmp_path):
    """D has its daily file and D+1 only its month zip: from the zip only the rows ending at D's midnight are added
    (the zip's copy of D's own rows used to be read twice)."""
    import shutil

    from chatlmp_nyiso.backcast import archive as arc

    root = copy(world, tmp_path)
    d1 = D0 + dt.timedelta(days=1)
    _real_layout_constraints(root, D0, [("00:00:00", "FAC_EARLY", -5.0), ("12:00:00", "FAC_NOON", -6.0)])
    shutil.rmtree(root / "rt-constraints" / d1.isoformat())  # this test's own copy
    rows = lambda day, xs: _RT_CONS + "".join(f"{day:%m/%d/%Y} {t},EDT,{fac},1990201, BASE CASE,{c:.2f}\n"
                                              for t, fac, c in xs)
    _month_zip(root, D0, {D0: rows(D0, [("00:00:00", "FAC_EARLY", -5.0), ("12:00:00", "FAC_NOON", -6.0)]),
                          d1: rows(d1, [("00:00:00", "FAC_LAST", -7.0), ("08:00:00", "FAC_MORNING", -8.0)])})
    t = arc.Archive(root).table("rt-constraints", D0)
    assert sorted(r.facility for r in t.records) == ["FAC_LAST", "FAC_NOON"], [r.facility for r in t.records]
    assert not [i for i in t.issues if i.kind == "missing"]


def test_a_day_read_from_a_month_zip_without_the_next_day_says_its_last_interval_is_unread(world, tmp_path):
    import shutil

    from chatlmp_nyiso.backcast import archive as arc

    root = copy(world, tmp_path)
    d1 = D0 + dt.timedelta(days=1)
    for d in (D0, d1):
        shutil.rmtree(root / "rt-constraints" / d.isoformat())  # this test's own copy
    _month_zip(root, D0, {D0: _RT_CONS + f"{D0:%m/%d/%Y} 12:00:00,EDT,FAC_NOON,1990201, BASE CASE,-6.00\n"})
    t = arc.Archive(root).table("rt-constraints", D0)
    assert [r.facility for r in t.records] == ["FAC_NOON"]
    assert any(i.kind == "missing" and d1.isoformat() in i.detail for i in t.issues), t.issues


def test_a_day_whose_next_real_time_constraint_file_is_not_recorded_says_its_last_interval_is_unread(world, tmp_path):
    from chatlmp_nyiso.backcast import archive as arc

    root = copy(world, tmp_path)
    d1 = D0 + dt.timedelta(days=1)
    t = arc.Archive(root).table("rt-constraints", d1)  # the world records no day after D1
    assert any(i.kind == "missing" and (d1 + dt.timedelta(days=1)).isoformat() in i.detail for i in t.issues), t.issues


# ---- net interchange is time-weighted per interface ----------------------------------------------------------
def test_an_off_grid_flow_row_weighs_by_the_time_it_holds(world, tmp_path):
    """The hourly net interchange counted every row of an interface as a whole 5-minute interval, so one
    off-grid stamp (RTD-CAM runs write them: data/flows.py) weighed as much as a full interval. Each row now holds from
    its stamp until the interface's next one, at most its 5 minutes. Hand-worked, HE16 of 2026-07-14 (15:00 to 16:00
    EDT): the scheduled interface flows v at every 5-minute stamp; a row at 15:02 posts 0. v holds 15:00-15:02 (120 s)
    and 15:05-16:00 (3,300 s), 0 holds 15:02-15:05 (180 s): mean = v x 3,420 / 3,600 = 0.95 v (the count mean was
    12 v / 13 = 0.923 v). Net interchange is minus the flow into New York, so it moves from -v to -0.95 v."""
    from world_helpers import rewrite, the_file

    from chatlmp_nyiso.backcast import e2 as E2
    from chatlmp_nyiso.backcast import provider as P

    clean = E2.NyisoE2Source(P.NyisoData(world.root)).aggregates(D0).set_index("hour")
    root = copy(world, tmp_path)
    at = f"{D0:%m/%d/%Y} 15:00,SCH - "

    def add_off_grid(lines):
        out = []
        for line in lines:
            out.append(line)
            if line.startswith(at):
                out.append(f"{D0:%m/%d/%Y} 15:02,SCH - SYNTH - NY,1990301,0.00,4000,-4000\n")
        return out

    rewrite(the_file(root, "interface-flows", D0), add_off_grid)
    got = E2.NyisoE2Source(P.NyisoData(root)).aggregates(D0).set_index("hour")
    assert got.net_interchange[16] == pytest.approx(clean.net_interchange[16] * 3420 / 3600), \
        (got.net_interchange[16], clean.net_interchange[16])
    others = [h for h in clean.index if h != 16]
    assert list(got.net_interchange[others]) == pytest.approx(list(clean.net_interchange[others]))


# ---- a lone repeated-hour row on the fall-back day --------------------------------------------------------
def _fall_flows(skip_daylight: str | None = None, skip_standard: str | None = None) -> bytes:
    """One scheduled interface's flows on 2026-11-01 (EDT ends at 02:00 EDT = 01:00 EST), 00:50 to 02:05, no zone
    column: the 1 AM hour twice, daylight pass first, as NYISO writes it. Each row's flow is its minute of the day in
    Eastern standard time, so a row read in the wrong pass is seen."""
    rows = ["Timestamp,Interface Name,Point ID,Flow (MWH),Positive Limit (MWH),Negative Limit (MWH)"]
    for h, m, std in [(0, 50, -60), (0, 55, -60)] + [(1, m, -60) for m in range(0, 60, 5)] + \
            [(1, m, 0) for m in range(0, 60, 5)] + [(2, 0, 0), (2, 5, 0)]:
        stamp = f"{h:02d}:{m:02d}"
        if (std and stamp == skip_daylight) or (not std and stamp == skip_standard and h == 1):
            continue
        rows.append(f"11/01/2026 {stamp},SCH - SYNTH - NY,1990301,{h * 60 + m + std:.2f},4000,-4000")
    return ("\n".join(rows) + "\n").encode()


@pytest.mark.parametrize("skip", ["01:20", "01:00"])
def test_a_lone_standard_time_row_of_the_repeated_hour_is_read_in_its_own_pass(skip):
    """In a file with no zone column, row order alone told the passes apart, per series: the first time a
    wall time of the repeated hour appeared it was read as daylight time. With the daylight row of 01:20 missing (the
    flow files routinely miss stamps), the standard-time 01:20 row was read as daylight, an hour early (interval end
    05:25Z; it is 06:25Z). A wall time that steps back inside the repeated hour starts the second pass, so every later
    row of that hour in the series is standard time."""
    from chatlmp_nyiso import data

    t = data.parse("interface-flows", _fall_flows(skip_daylight=skip), name="20261101ExternalLimitsFlows.csv")
    for r in t.records:  # flow = minutes since 00:00 EST of the row's stamp, so the end follows from it
        begin = dt.datetime(2026, 11, 1, 5, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=r.flow_mw)
        assert r.interval_end == begin + dt.timedelta(minutes=5), (r.flow_mw, r.interval_end)
    lone = [r for r in t.records if r.flow_mw == 60 + int(skip[3:])]
    assert len(lone) == 1 and lone[0].interval_end.hour == 6, lone
    assert any(i.kind == "missing" for i in t.issues), t.issues  # the daylight row is the one missing


def test_a_lone_daylight_row_of_the_repeated_hour_stays_daylight():
    from chatlmp_nyiso import data

    t = data.parse("interface-flows", _fall_flows(skip_standard="01:20"), name="20261101ExternalLimitsFlows.csv")
    for r in t.records:
        begin = dt.datetime(2026, 11, 1, 5, tzinfo=dt.timezone.utc) + dt.timedelta(minutes=r.flow_mw)
        assert r.interval_end == begin + dt.timedelta(minutes=5), (r.flow_mw, r.interval_end)


# ---- retired generators ------------------------------------------------------------------------------------
_GEN_LIST = ('"Generator Name","Generator PTID","Aggregation PTID","Subzone","Zone","Latitude","Longitude","Active"\n'
             '"LIVE___1",1910001,,"SYNTH SUB","CAPITL",42.0,-74.0,Y\n'
             '"RETIRED___1",1910002,,"SYNTH SUB","CAPITL",42.1,-74.1,N\n')


def test_a_retired_generator_is_not_a_live_node_after_its_list(tmp_path):
    """`node_rows` wrote an open end for every row, Active=N included, so a price on a retired unit's PTID in any
    later year resolved to a live node. An inactive generator now ends on the list's own day (it retired on or before
    it), and says so."""
    from chatlmp_markets.nodes.registry import NODE_COLUMNS, load

    from chatlmp_nyiso import data

    day = dt.date(2026, 11, 5)
    rows = data.registry.node_rows(data.parse("generators", _GEN_LIST.encode(), name="generator.csv").records, day,
                                   "P-19 of 2026-11-05")
    by = {r["id"]: r for r in rows}
    assert by["1910001"]["effective_to"] == "" and by["1910002"]["effective_to"] == day.isoformat()
    assert "retired on or before 2026-11-05" in by["1910002"]["source"]
    (tmp_path / "nodes.csv").write_text(",".join(NODE_COLUMNS) + "\n" + "".join(
        ",".join(f'"{r[c]}"' for c in NODE_COLUMNS) + "\n" for r in rows))
    reg = load(tmp_path, "nyiso")
    assert reg.node("1910002", day).name == "RETIRED___1"
    with pytest.raises(KeyError):
        reg.node("1910002", dt.date(2030, 1, 1))
    assert reg.node("1910001", dt.date(2030, 1, 1)).name == "LIVE___1"


def test_an_inactive_generator_that_is_an_active_transmission_node_stays_live():
    """A generator and an active transmission node can share a PTID (data/registry.py); the node list still names this
    one, so it is priced after the list's day."""
    from chatlmp_nyiso import data

    day = dt.date(2026, 11, 5)
    nodes = '"Node Name","PTID","Subzone","Zone"\n"SYNTH 115KV",1910002,"SYNTH SUB","CAPITL"\n'
    recs = [*data.parse("generators", _GEN_LIST.encode(), name="generator.csv").records,
            *data.parse("transmission-nodes", nodes.encode(), name="activetransmissionnodes.csv").records]
    by = {r["id"]: r for r in data.registry.node_rows(recs, day, "P-19 and P-66 of 2026-11-05")}
    assert by["1910002"]["effective_to"] == "" and "retired" not in by["1910002"]["source"], by["1910002"]


def test_an_inactive_point_is_listed_out_of_scope_with_its_reason():
    """The match dropped inactive points silently: in neither match.csv nor out_of_scope.csv."""
    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes.sources import Point

    pts = [Point(1, "MARRETT___1", "SUB", "CAPITL", -73.6, 40.6, True, "generators"),
           Point(2, "OLDPLANT___1", "SUB", "CAPITL", -73.7, 40.7, False, "generators")]
    stations, oos, target_of = M.build_stations(M.Inputs(pts, set(), [], {}, [], [], "2026-01-02"))
    assert [(p.name, c) for p, c in oos] == [("OLDPLANT___1", "inactive")]
    assert 2 not in target_of


# ---- curated placements, by whom ----------------------------------------------------------------------------
def test_an_agents_curation_is_no_reference_and_every_curated_placement_shows_in_the_outputs(tmp_path):
    """Every curated row, an agent's included, entered the gate's reference, so a wrong agent guess moved the
    auto-accept gate from ok to unmeasured; and `output.tables` showed no curated placement: match.csv and the queue
    still said `queued` with a reason that was no longer true. Through this package's match on the synthetic world of
    tests/test_nodes.py: the shared matcher takes only the owner's rows as reference (chatlmp-markets guards, owner
    rule), and match.csv shows each curated placement as `curated` with its provenance, out of the queue."""
    from chatlmp_markets.nodes.curation import CurationStore
    from test_nodes import NAMES
    from test_nodes import world as node_world

    from chatlmp_nyiso.nodes import match as M
    from chatlmp_nyiso.nodes import output

    inputs, net = node_world(n=80)
    clean = M.run(inputs, net)
    s = CurationStore(tmp_path / "curation")
    first = f"G:{NAMES[0]}"
    s.decide([{"target": first, "action": "match", "site": "S0", "lon": -79.0, "lat": 41.0,
               "site_name": f"{NAMES[0].title()} Substation"}], actor="owner")
    wrong = [f"G:{n}" for n in NAMES[1:6]]
    s.decide([{"target": t, "action": "match", "site": "S40", "lon": -79.0, "lat": 42.8, "site_name": "a wrong guess"}
              for t in wrong], actor="agent-probe")
    out = M.run(inputs, net, curated=s.decisions())
    assert out["gate"]["ok"] is clean["gate"]["ok"] is True, (out["gate"], clean["gate"])
    assert out["holdout"]["not_reference"].get("agent-curated") == len(wrong), out["holdout"]["not_reference"]
    t = output.tables(out, net, out["would"], inputs.day)
    rows = {r["station"]: r for r in t.match}
    assert rows[first]["status"] == "curated" and rows[first]["review"] == "owner-curated"
    assert rows[first]["site"] == "S0" and rows[first]["bus"] != "", rows[first]
    assert all(rows[w]["status"] == "curated" and rows[w]["review"] == "agent-curated" for w in wrong)
    queued = {r["station"] for r in t.queue}
    assert not queued & {first, *wrong}, queued & {first, *wrong}
    assert t.coverage["by_class"]["generators"]["curated"] == 1 + len(wrong)


# ---- the masked guard reads the header, on every input -----------------------------------------------------
_MASKED_HEAD = "Date Time,Masked Gen ID,Market,Upper Oper Limit\n01JUL2026:04:00:00,12345678,DAM,100\n"


@pytest.mark.parametrize("name", ["gen_bids.csv", "GenBid.csv", "july_offers.csv", "tranbid.csv"])
def test_a_renamed_masked_bid_file_is_refused_by_its_columns(tmp_path, name):
    """`refuse_masked` matched the base name only, so a renamed bid file passed it (gen_bids.csv, GenBid.csv,
    tranbid.csv, july_offers.csv, bids.zip, genbids/data.csv all passed); its masked ID columns now refuse it."""
    from chatlmp_nyiso.nodes import sources

    f = tmp_path / name
    f.write_text(_MASKED_HEAD)
    with pytest.raises(sources.MaskedInputError):
        sources.refuse_masked(f)
    with pytest.raises(sources.MaskedInputError):
        sources.priced(f)


def test_a_masked_bid_file_inside_a_renamed_zip_is_refused(tmp_path):
    import zipfile

    from chatlmp_nyiso.nodes import sources

    z = tmp_path / "bids.zip"
    with zipfile.ZipFile(z, "w") as w:
        w.writestr("data.csv", _MASKED_HEAD)
    with pytest.raises(sources.MaskedInputError, match="data.csv"):
        sources.refuse_masked(z)


def test_the_node_run_refuses_a_masked_file_among_any_of_its_inputs(tmp_path):
    """The run read several inputs (the constraint files, the appendix, the zones) without the guard: a masked file
    given as the day-ahead constraints stops it before anything is read."""
    import json

    from chatlmp_nyiso.nodes import __main__ as run_nodes
    from chatlmp_nyiso.nodes import sources

    bad = tmp_path / "20261105DAMLimitingConstraints.csv"
    bad.write_text(_MASKED_HEAD)
    cfg = {k: str(tmp_path / f"{k}.csv") for k in ("generators", "transmission", "priced", "zones", "gold_book",
                                                       "counties", "eia860", "slice", "core", "decisions", "footprint",
                                                       "gpkg")}
    cfg.update(dam_constraints=str(bad), day="2026-11-05")
    (tmp_path / "inputs.json").write_text(json.dumps(cfg))
    with pytest.raises(sources.MaskedInputError, match="DAMLimitingConstraints"):
        run_nodes.main(["--inputs", str(tmp_path / "inputs.json"), "--out", str(tmp_path / "out")])


def test_the_lists_with_no_masked_column_still_pass_the_guard():
    from chatlmp_nyiso.nodes import sources

    sources.refuse_masked("tests/fixtures/nyiso/generator.csv", "tests/fixtures/nyiso/activetransmissionnodes.csv",
                          "tests/fixtures/nyiso/20261105DAMLimitingConstraints.csv")


# ---- shared fixes, proved through this package's surface ------------------------------------------------------------
def _cli(tmp_path, *args):
    from world_helpers import env_for, op

    return op(env_for(tmp_path, tmp_path / "no-archive-here"), *args)


def test_doctor_names_nyisos_archive_and_where_it_looks(tmp_path):
    """`doctor` listed NYISO only under its parameter tables, so a wrong
    archive path showed nowhere. It now lists `nyiso_archive` with the folder it reads and the variable that moves it."""
    _, out = _cli(tmp_path, "doctor", "--no-ui")
    ins = {i["id"]: i for i in out.get("error", {}).get("details", out)["inputs"]}
    a = ins["nyiso_archive"]
    assert a["present"] is False and a["path"] == str(tmp_path / "no-archive-here"), a
    assert "CHATLMP_NYISO_ARCHIVE" in a["get"] and a["missing"], a


def test_the_guide_run_from_this_checkout_is_nyisos_own_and_says_how_to_install(tmp_path):
    """The guide is looked for beside the package and at a checkout's root: run from this checkout (an editable
    install), `markets guide --market nyiso` said the package ships no guide. Nothing an agent could reach said how to
    install a market package; the printed guide now
    names the set of packages, this market's import command and its archive variable."""
    _, out = _cli(tmp_path, "markets", "guide", "--market", "nyiso")
    assert out["guide"].startswith("# NYISO on Chat LMP"), out["guide"][:200]
    assert "ships no guide" not in " ".join(out.get("notes", []) + [out["text"]])
    text = out["text"]
    assert "## Installing and pointing at data" in text, text[:500]
    assert "CHATLMP_NYISO_ARCHIVE" in text
    assert "chatlmp nyiso import --files" in out["guide"]  # how this market's folder is filled


def test_nyisos_matcher_refuses_masked_anchors_and_curated_masked_ids():
    """The guard checked targets only, so an anchor from a masked source,
    or a curated placement keyed by a masked-shaped id, reached placement. Through this package's matcher config
    (`match.CONFIG.masked_patterns`, NYISO's masked IDs are long digit runs) both are refused."""
    from chatlmp_markets.nodes.matcher import Anchor, MaskedCodeError, Matcher, Placement, Target

    from chatlmp_nyiso.nodes.lexicon import LEXICON
    from chatlmp_nyiso.nodes.match import CONFIG

    t = Target("G:MARRETT", {"MARRETT": "code"})
    for kw in ({"anchors": [Anchor("G:MARRETT", "position", -73.6, 40.6, source="masked offer bids")]},
               {"anchors": [Anchor("12345678", "position", -73.6, 40.6, source="eia860")]},
               {"placements": {"12345678": Placement("12345678", None, -73.6, 40.6, "curated", review="owner-curated")}}):
        with pytest.raises(MaskedCodeError):
            Matcher([t], [], lexicon=LEXICON, config=CONFIG, **kw)
    assert CONFIG.masked_patterns  # declared (a Matcher refuses a config that leaves it undeclared)


def test_a_snapshot_is_filed_under_nyisos_day_in_the_evening(tmp_path):
    """A list with no date in its name is filed under the day it is imported on NYISO's clock (Eastern), not the UTC
    date: at 20:00 EST on 2026-11-09 (01:00 UTC on 2026-11-10) it goes under 2026-11-09."""
    from chatlmp_nyiso.files import import_files

    f = tmp_path / "downloads" / "tp.csv"
    f.parent.mkdir()
    f.write_text('"Transmission Owner","Subzone","Zone"\n"SYNTH TO","SYNTH SUB","SYNTH ZONE A"\n')
    now = dt.datetime(2026, 11, 10, 1, 0, tzinfo=dt.timezone.utc)
    [row] = import_files([f], tmp_path / "archive", now=now)
    assert (row.status, row.product, row.day) == ("filed", "subzones", "2026-11-09"), row


def test_backcast_run_on_an_unmarked_archive_says_it_is_not_invented(world, tmp_path):
    root = copy(world, tmp_path)
    (root / SYNTHETIC_FILE).unlink()  # this test's own copy
    _, out = scorer("E0", "--root", str(root), "--day", D0.isoformat())
    assert out["synthetic"] is None and out["provenance"]["synthetic"] is False, (out["synthetic"], out["provenance"])
