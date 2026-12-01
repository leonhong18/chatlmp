"""Guards of the node matcher, its curation store, lexicon and registry.

Synthetic rows only: every site, target and decision here is invented."""
from __future__ import annotations

import json

import numpy as np
import pytest

from chatlmp_markets.nodes import curation as C
from chatlmp_markets.nodes import lexicon as L
from chatlmp_markets.nodes import matcher as M
from chatlmp_markets.nodes import registry as R

NO_MASKED = M.MatchConfig(masked_patterns=())  # these worlds publish no masked codes, declared (there is no default)


# ---- only the owner's decisions are reference truth ----------------------------------------------------------------
def _two_curated(tmp_path):
    s = C.CurationStore(tmp_path / "toy")
    s.decide([{"target": "NODE-A", "action": "match", "site": 7, "lon": -90.0, "lat": 40.0, "site_name": "X"}],
             actor="agent-7")
    s.decide([{"target": "NODE-B", "action": "match", "site": 8, "lon": -90.05, "lat": 40.02, "site_name": "Y"}],
             actor=C.OWNER)
    return s


def test_an_agents_curated_row_places_its_target_but_is_not_reference_truth(tmp_path):
    placed = C.effective(_two_curated(tmp_path).decisions())[0]
    assert placed["NODE-A"].review == C.AGENT_CURATED and placed["NODE-B"].review == C.OWNER_CURATED
    sites = [M.Site(7, -90.0, 40.0, (138.0,), {"X": "osm"}, "X"), M.Site(8, -90.05, 40.02, (138.0,), {"Y": "osm"}, "Y")]
    m = M.Matcher([M.Target("NODE-A", {"X": "code"}), M.Target("NODE-B", {"Y": "code"})], sites, placements=placed,
                  config=NO_MASKED)
    assert set(m.state().pos) == {"NODE-A", "NODE-B"}  # the agent's row still places its target, visibly
    assert set(m.truth()) == {"NODE-B"}  # but only the owner's is a reference: it trains and is held out
    rep = m.holdout(folds=1, thresholds=(M.ACCEPT,))
    assert rep["reference"] == {"curated": 1} and rep["all"]["blind"][str(M.ACCEPT)]["n"] == 1
    assert rep["not_reference"] == {C.AGENT_CURATED: 1}
    # a curated placement that states no owner provenance is no reference either, under any confidence
    m.placed["NODE-A"] = M.Placement("NODE-A", 7, -90.0, 40.0, "curated", "high")
    assert set(m.truth()) == {"NODE-B"} and m.not_reference() == {"auto": 1}


def test_a_diagnostic_holdout_over_every_curated_row_opens_no_gate(tmp_path):
    """A market may measure what its agents' labels would give (IESO's `Outcome.diagnostic`), but only by asking for
    it, and such a holdout never opens the gate."""
    placed = C.effective(_two_curated(tmp_path).decisions())[0]
    sites = [M.Site(7, -90.0, 40.0, (138.0,), {"X": "osm"}, "X"), M.Site(8, -90.05, 40.02, (138.0,), {"Y": "osm"}, "Y")]
    targets = [M.Target("NODE-A", {"X": "code"}), M.Target("NODE-B", {"Y": "code"})]
    d = M.Matcher(targets, sites, placements=placed, reference="all-curated", config=NO_MASKED)
    assert set(d.truth()) == {"NODE-A", "NODE-B"} and d.not_reference() == {}
    rep = d.holdout(folds=1, thresholds=(M.ACCEPT,))
    assert rep["reference"] == {"curated": 2} and rep["reference_rule"] == "all-curated"
    fake = {**rep, "all": {"blind": {str(M.ACCEPT): {"accepted": 500, "right": 500, "precision": 1.0}}}, "by_method": {}}
    g = M.gate(fake)
    assert g["ok"] is False and "diagnostic" in g["why"]
    assert M.gate({**fake, "reference_rule": "owner"})["ok"] is True  # the same counts open an owner holdout
    with pytest.raises(ValueError, match="reference"):
        M.Matcher(targets, sites, reference="agents", config=NO_MASKED)


def test_every_write_names_its_actor(tmp_path):
    s = C.CurationStore(tmp_path / "toy")
    item = {"target": "N", "action": "place", "lon": -90.0, "lat": 40.0}
    with pytest.raises(TypeError):
        s.decide([item])
    with pytest.raises(TypeError):
        s.clear(["N"])
    with pytest.raises(TypeError):
        s.defer("N")
    with pytest.raises(TypeError):
        s.import_({"format": C.FORMAT, "version": 1, "decisions": []})
    for bad in ("", "  ", None, 7):
        with pytest.raises(ValueError, match="actor"):
            s.decide([item], actor=bad)
        with pytest.raises(ValueError, match="actor"):
            s.clear(["N"], actor=bad)
    assert s.decisions() == {} and s.journal() == []  # nothing was written


def test_an_import_cannot_claim_owner_provenance(tmp_path):
    src = _two_curated(tmp_path)
    doc = json.loads(json.dumps(src.export()))
    agent_row = next(r for r in doc["decisions"] if r["target"] == "NODE-A")
    # an export edited to say the agent's row is the owner's, its actor left as it was: refused, nothing applied
    edited = {**doc, "decisions": [{**r, "provenance": C.OWNER_CURATED} if r is agent_row else r for r in doc["decisions"]]}
    dst = C.CurationStore(tmp_path / "other")
    with pytest.raises(ValueError, match="provenance"):
        dst.import_(edited, actor=C.OWNER)
    assert dst.decisions() == {}
    # the agent's row edited to claim the owner in both columns, or credited to no one: the file alone never makes
    # a row the owner's, so the owner's import refuses it unless the owner vouches for the file's owner rows
    for forged in ({**agent_row, "provenance": C.OWNER_CURATED, "actor": C.OWNER},
                   {**agent_row, "provenance": "", "actor": ""}):
        with pytest.raises(ValueError, match="owner_rows"):
            dst.import_({**doc, "decisions": [forged]}, actor=C.OWNER)
    with pytest.raises(ValueError, match="owner_rows"):  # the true export too: its NODE-B is credited to the owner
        dst.import_(doc, actor=C.OWNER)
    assert dst.decisions() == {}
    # vouched for, the owner's import keeps each row's own actor; the provenance follows it, never the file's column
    dst.import_(doc, actor=C.OWNER, owner_rows=True)
    got = dst.decisions()
    assert (got["NODE-A"]["actor"], got["NODE-A"]["provenance"]) == ("agent-7", C.AGENT_CURATED)
    assert (got["NODE-B"]["actor"], got["NODE-B"]["provenance"]) == (C.OWNER, C.OWNER_CURATED)
    # anyone else's import makes every row the importer's, whatever the file says
    claimed = {**doc, "decisions": [{**agent_row, "provenance": C.OWNER_CURATED, "actor": C.OWNER}]}
    third = C.CurationStore(tmp_path / "third")
    third.import_(claimed, actor="agent-9")
    assert {(r["actor"], r["provenance"]) for r in third.decisions().values()} == {("agent-9", C.AGENT_CURATED)}


# ---- the gate compares counts, not a rounded precision -------------------------------------------------------------
def _report(accepted, right, by_method=None):
    """A holdout report as `Matcher.holdout` builds it: precision rounded to three places, for display."""
    row = {"accepted": accepted, "right": right, "precision": round(right / accepted, 3) if accepted else None,
           "ci95": M.wilson(right, accepted)}
    by = by_method or {"match-graph": (accepted, right)}
    return {"accept": M.ACCEPT, "all": {"blind": {str(M.ACCEPT): row}},
            "by_method": {m: {"accepted": a, "right": r, "precision": round(r / a, 3) if a else None}
                          for m, (a, r) in by.items()}}


@pytest.mark.parametrize("accepted, right, ok", [
    (191, 189, False),  # 98.953%: rounds to 0.990
    (96, 95, False),  # 98.958%
    (99, 98, False),  # 98.990%
    (199, 197, False),  # 98.995%
    (499, 494, False),  # 98.998%
    (100, 99, True),  # exactly 99%: at the floor
    (200, 198, True),
    (50, 50, True),
])
def test_the_gate_opens_only_at_or_above_its_floor(accepted, right, ok):
    g = M.gate(_report(accepted, right))
    assert g["ok"] is ok, g["why"]
    assert g["precision"] == round(right / accepted, 3)  # shown rounded; compared exact


def test_a_method_below_the_floor_by_less_than_the_rounding_holds_the_gate():
    # 300/300 overall would pass; the fusion method's own 98/99 is 98.99%, which rounds to 0.990
    g = M.gate(_report(399, 398, {"match-graph": (300, 300), "match-fusion": (99, 98)}))
    assert g["ok"] is False and "match-fusion" in g["why"]


# ---- right means the truth's own site when the truth names one ------------------------------------------------------
NAMES = M.Model(np.array([{"name_exact": 4.0, "name_primary": 2.0, "locality_far": -20.0, "volt_match": 1.0}.get(f, 0.0)
                          for f in M.FEATURES]), 4.0)  # a fit that trusts names; the holdout's counting is under test


def _fixed_fit(m: M.Matcher) -> M.Matcher:
    m.train = lambda exclude=(), S=None: NAMES
    return m


def _near_yard_world(near_km: float):
    """T is truly at yard 30 (unnamed in the source); yard 31, named CEDAR like T, is `near_km` east of it. A county
    locality covers both. Blind, the pass picks yard 31."""
    dlon = near_km / (M.KM * np.cos(np.radians(31.0)))
    sites = [M.Site(30, -97.0, 31.0, (138.0,), {}, "Unnamed yard"),
             M.Site(31, -97.0 + dlon, 31.0, (138.0,), {"CEDAR": "osm"}, "Cedar")]
    placed = {"T": M.Placement("T", 30, -97.0, 31.0, "curated", "curated", review=C.OWNER_CURATED)}
    anchors = [M.Anchor("T", "locality", -97.0, 31.0, radius_km=20.0, source="county")]
    return _fixed_fit(M.Matcher([M.Target("T", {"CEDAR": "code"}, frozenset({138.0}))], sites, anchors=anchors,
                                placements=placed, config=M.MatchConfig(ref_lat=31.0, masked_patterns=())))


def test_a_different_yard_within_right_km_is_a_near_miss_not_right():
    m = _near_yard_world(1.0)
    assert m.cfg.right_km == 1.5
    rep = m.holdout(folds=1, thresholds=(0.0,), accept=0.0)
    row = rep["all"]["blind"]["0.0"]
    assert (row["accepted"], row["right"], row.get("near")) == (1, 0, 1)
    assert rep["wrong"] == [{"target": "T", "site": 31, "p": rep["wrong"][0]["p"], "near": True}]
    assert rep["by_method"]["match-fusion"]["near"] == 1
    # farther than right_km it is plainly wrong, not near
    row = _near_yard_world(3.0).holdout(folds=1, thresholds=(0.0,), accept=0.0)["all"]["blind"]["0.0"]
    assert (row["accepted"], row["right"], row["near"]) == (1, 0, 0)
    # with no site id in the truth (a curated point), a pick within right_km is right
    m.placed["T"] = M.Placement("T", None, -97.0, 31.0, "curated", "curated", review=C.OWNER_CURATED)
    row = m.holdout(folds=1, thresholds=(0.0,), accept=0.0)["all"]["blind"]["0.0"]
    assert (row["accepted"], row["right"], row["near"]) == (1, 1, 0)
    m.placed["T"] = M.Placement("T", float("nan"), -97.0, 31.0, "curated", "curated", review=C.OWNER_CURATED)
    row = m.holdout(folds=1, thresholds=(0.0,), accept=0.0)["all"]["blind"]["0.0"]  # a NaN id names no site
    assert (row["accepted"], row["right"], row["near"]) == (1, 1, 0)


def test_precision_is_documented_as_the_right_site():
    assert "site id" in M.Matcher.holdout.__doc__ and "near" in M.Matcher.holdout.__doc__
    assert "site id" in M.__doc__ and "near miss" in M.__doc__


# ---- a record that copies an earlier match is no evidence; one record is one class ---------------------------------
def test_a_non_independent_anchor_does_not_place_its_target():
    sites = [M.Site(1, -97.0, 31.0, (138.0,), {}, "Yard")]
    targets = {"U": M.Target("U", {}, frozenset({138.0}))}
    copied = M.Anchor("U", "position", -97.0, 31.0, confidence="high", source="copy", independent=False)
    assert M.place_anchored(targets, sites, [copied], {}) == {}
    own = M.Anchor("U", "position", -97.0, 31.0, confidence="high", source="eia")
    assert list(M.place_anchored(targets, sites, [own], {})) == ["U"]
    # nor does a copied site anchor locate it in the research step
    copied_site = M.Anchor("U", "site", -97.0, 31.0, 1, "high", "research", independent=False)
    assert M.locate_research(sites, [copied_site], {}, ["U"])[0] == {}
    # nor is a copied locality evidence in scoring: it adds no class (nor any candidate)
    loc = M.Anchor("U", "locality", -97.0, 31.0, radius_km=10.0, source="copy", independent=False)
    m = M.Matcher(list(targets.values()), sites, anchors=[loc], config=NO_MASKED)
    assert m.score("U", m.state(), NAMES) == []
    m = M.Matcher(list(targets.values()), sites, anchors=[M.Anchor(**{**loc.__dict__, "independent": True})],
                  config=NO_MASKED)
    assert "locality" in m.score("U", m.state(), NAMES)[0]["classes"]


def test_an_anchor_id_and_a_locality_of_one_record_without_rows_are_one_class():
    sites = [M.Site(1, -97.0, 31.0, (138.0,), {}, "Unnamed")]
    a = [M.Anchor("U", "site", -97.0, 31.0, 1, "high", "decoder", "row 12"),
         M.Anchor("U", "locality", -97.01, 31.0, radius_km=10.0, source="decoder", detail="row 12")]
    w = M.Model(np.array([8.0 if f == "anchor_id" else 0.0 for f in M.FEATURES]), 4.0)
    m = M.Matcher([M.Target("U", {}, frozenset({138.0}))], sites, anchors=a, config=NO_MASKED)
    top = m.score("U", m.state(), w)[0]
    assert top["classes"] == "anchor+locality" and not top["policy_ok"]
    # two records (another source) are two classes
    b = [a[0], M.Anchor("U", "locality", -97.01, 31.0, radius_km=10.0, source="county list", detail="Lamb")]
    m = M.Matcher([M.Target("U", {}, frozenset({138.0}))], sites, anchors=b, config=NO_MASKED)
    assert m.score("U", m.state(), w)[0]["policy_ok"]


# ---- a locality built from a fold-mate's position is hidden with that fold -----------------------------------------
def _fold_mates():
    """C is named CEDAR like yard 30; its only locality was built from reference B's position (`basis`). Hidden
    together, C has a name and nothing else, so the policy holds it."""
    sites = [M.Site(20, -97.02, 31.0, (138.0,), {}, "Unnamed"), M.Site(30, -97.0, 31.0, (138.0,), {"CEDAR": "osm"}, "Cedar")]
    placed = {t: M.Placement(t, sid, lon, 31.0, "curated", "curated", review=C.OWNER_CURATED)
              for t, sid, lon in (("B", 20, -97.02), ("C", 30, -97.0))}
    loc = M.Anchor("C", "locality", -97.02, 31.0, radius_km=10.0, source="electrical", detail="closest to B", basis=("B",))
    return _fixed_fit(M.Matcher([M.Target("B", {}, frozenset({138.0})), M.Target("C", {"CEDAR": "code"}, frozenset({138.0}))],
                                sites, anchors=[loc], placements=placed,
                                config=M.MatchConfig(ref_lat=31.0, masked_patterns=())))


def test_a_locality_built_from_a_hidden_reference_is_hidden_with_it():
    m = _fold_mates()
    seen = {s["site"]: s for s in m.score("C", m.state(hide={"C"}), NAMES)}
    assert "locality" in seen[30]["classes"]  # B is not hidden: the anchor stands
    seen = {s["site"]: s for s in m.score("C", m.state(hide={"B", "C"}), NAMES)}
    assert 30 in seen and "locality" not in seen[30]["classes"]  # B hidden too: the anchor goes with it
    rep = m.holdout(folds=1, thresholds=(0.0,), accept=0.0)  # one fold: B and C hidden together
    assert rep["all"]["blind"]["0.0"]["accepted"] == 0  # C's name alone is no placement
    rep = m.holdout(folds=2, thresholds=(0.0,), accept=0.0)  # two folds: B stays visible while C is held out
    assert (rep["all"]["blind"]["0.0"]["accepted"], rep["all"]["blind"]["0.0"]["right"]) == (1, 1)
    assert M.Anchor("C", "locality", basis="B").basis == ("B",) and M.Anchor("C", "locality").basis == ()


# ---- a site id keeps its own type ------------------------------------------------------------------------------------
def test_a_site_id_with_leading_zeros_stays_text(tmp_path):
    s = C.CurationStore(tmp_path / "toy")
    s.decide([{"target": "A", "action": "match", "site": "0042", "lon": -90.0, "lat": 40.0, "site_name": "Z"},
              {"target": "B", "action": "match", "site": 42, "lon": -90.1, "lat": 40.0, "site_name": "Q"},
              {"target": "D", "action": "reject", "prior": {"method": "match-graph", "site": "0042", "lon": -80.0,
                                                            "lat": 35.0}}], actor=C.OWNER)
    d = s.decisions()  # read back from decisions.csv
    assert d["A"]["site"] == "0042" and d["B"]["site"] == 42 and d["D"]["prior_site"] == "0042"
    assert C._site("42.0") == 42 and C._site("-7") == -7 and C._site("0042.0") == "0042.0"
    placed, barred, _, _ = C.effective(d)
    assert placed["A"].site == "0042" and placed["B"].site == 42
    geo = M._Geo(40.0)
    assert M.is_barred(barred["D"], "0042", -70.0, 30.0, geo) and not M.is_barred(barred["D"], 42, -70.0, 30.0, geo)
    # a curated "0042" holds its own site, and only it
    sites = [M.Site("0042", -90.0, 40.0, (), {}, "Z", graph_key="Y1"), M.Site("42", -90.1, 40.0, (), {}, "Q", graph_key="Y2")]
    m = M.Matcher([M.Target("A"), M.Target("B")], sites, placements={"A": placed["A"], "B": placed["B"]},
                  config=NO_MASKED)
    # a market with text ids that look like integers: compared as text, a curated 42 is that market's "42"
    assert m.state().graph_at == {"A": "Y1", "B": "Y2"}
    assert M.is_barred([(42, np.nan, np.nan)], "42", -70.0, 30.0, geo)
    assert m.by_id.get(42) == m.by_id.get("42") == 1 and 42 in m.by_id and m.by_id["0042"] == 0


# ---- an unknown action is refused, not ignored ------------------------------------------------------------------------
def test_a_hand_edited_unknown_action_is_refused(tmp_path):
    s = C.CurationStore(tmp_path / "toy")
    s.decide([{"target": "N1", "action": "match", "site": 7, "lon": -90.0, "lat": 40.0, "site_name": "X"}], actor=C.OWNER)
    p = s.root / "decisions.csv"
    good = p.read_text()
    p.write_text(good.replace(",match,", ",Match,"))
    with pytest.raises(ValueError, match=r"(?s)decisions.csv.*line 2: target 'N1': action 'Match'"):
        s.decisions()
    with pytest.raises(ValueError, match="'Match'"):  # nor does a later write go on over it
        s.decide([{"target": "N2", "action": "place", "lon": -90.0, "lat": 40.0}], actor=C.OWNER)
    with pytest.raises(ValueError, match="'Match'"):
        C.effective({"N1": {"target": "N1", "action": "Match", "lon": -90.0, "lat": 40.0}})
    # an agent's row hand-edited to the owner's provenance is refused the same way
    p.write_text(good)
    s.decide([{"target": "N3", "action": "place", "lon": -90.0, "lat": 40.0}], actor="agent-7")
    p.write_text(p.read_text().replace(C.AGENT_CURATED, C.OWNER_CURATED))
    with pytest.raises(ValueError, match="provenance"):
        s.decisions()
    # a placing row whose position was blanked by hand is refused, not dropped by `effective`
    p.write_text(good.replace(",-90.0,40.0,", ",,40.0,"))
    with pytest.raises(ValueError, match="match needs a finite lon and lat"):
        s.decisions()


# ---- names keep their accented letters, and a kV tag is a whole word -------------------------------------------------
def test_accents_fold_and_kv_strips_only_a_tag():
    assert L.code_key("PEÑA") == "PENA" and L.code_key("Peña") == "PENA" != L.code_key("PEA")
    lex = L.Lexicon()
    assert lex.norm("Peña Substation") == "PENA" and lex.words("Peña Blanca") == {"PENA", "BLANCA"}
    assert lex.norm("Québec") == "QUEBEC" and L.name_tier(lex.norm("PEÑA"), lex.norm("Pena")) == 3
    assert lex.norm("9 KVITEK") == "9KVITEK" and lex.words("9 KVITEK") == {"9", "KVITEK"}
    assert lex.norm("ABC 138 KV") == "ABC" and lex.norm("Rock & Roll Switchyard 345/138KV") == "ROCKANDROLL"
    assert lex.norm("Mill 69kV") == "MILL" and lex.norm("Mill 69kV-1") == "MILL1"


# ---- the registry wants finite coordinates and exactly its columns --------------------------------------------------
def _refused(tmp_path, header, row) -> str:
    (tmp_path / "nodes.csv").write_text(header + "\n" + row + "\n")
    with pytest.raises(R.RegistryError) as e:
        R.load(tmp_path, "toy")
    return " ".join(e.value.errors)


def test_the_registry_refuses_non_finite_numbers_and_unknown_columns(tmp_path):
    head = ",".join(R.NODE_COLUMNS)
    assert "lon 'nan' is not a finite number" in _refused(tmp_path, head, "N1,pnode,One,ST1,138,A,,nan,40,2026-01-01,,synthetic")
    assert "lat 'inf'" in _refused(tmp_path, head, "N1,pnode,One,ST1,138,A,,-90,inf,2026-01-01,,synthetic")
    assert "kv '-inf'" in _refused(tmp_path, head, "N1,pnode,One,ST1,-inf,A,,-90,40,2026-01-01,,synthetic")
    assert "columns must be exactly" in _refused(tmp_path, head + ",extra",
                                                 "N1,pnode,One,ST1,138,A,,-90,40,2026-01-01,,synthetic,x")
    assert "13 cells, but the header has 12" in _refused(tmp_path, head,
                                                         "N1,pnode,One,ST1,138,A,,-90,40,2026-01-01,,synthetic,surplus")
    assert "11 cells" in _refused(tmp_path, head, "N1,pnode,One,ST1,138,A,,-90,40,2026-01-01,")
    (tmp_path / "nodes.csv").write_text(head + "\nN1,pnode,One,ST1,138,A,,-90,40,2026-01-01,,synthetic\n")
    assert R.load(tmp_path, "toy").node("N1", R.parse_day("2026-02-01")).lon == -90.0
    with pytest.raises(R.ModelError, match="lat"):  # a Node built in code is held to it too
        R.Node("N1", "pnode", R.parse_day("2026-01-01"), lon=-90.0, lat=float("nan"))
    assert R.Node("N1", "pnode", R.parse_day("2026-01-01"), kv=np.int64(138), lon=np.float64(-90.0)).kv == 138
