"""The agent documentation: every statement an agent driving CAISO must be told (the shared statements and CAISO's own)
is stated in the guide, in each `caiso.*` op's help and result, and through the `MarketData` hooks in each generic op's help
(up to the shared budget), result and `markets guide` (`commands/notes.py` is their one source); the skill recipe, the
benchmark tasks and the public-readiness rules hold."""
from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest
import yaml

import caiso_world as CW
import hardening_support as H
from chatlmp_caiso.commands import notes as N
from chatlmp_markets.commands.common import NOTE as SHARED

GUIDE = H.ROOT / "docs" / "guide" / "caiso.md"
RECIPE = H.ROOT / "docs" / "skill-recipe.md"
TASKS = H.ROOT / "bench" / "tasks-caiso.yaml"
# what an agent must be told, phrase by phrase (case-insensitive): the words an agent must see
MANDATORY = {
    "which components and their signs": ["four components", "sign +1", "MGHG"],
    "the reference": ["distributed-load reference", "not a single bus"],
    "the time base": ["OASIS times are GMT", "hour-ending 25", "HE25"],
    "the offer-disclosure lag": ["90 days", "T+90", "masked"],
    "masked offers are never attributed": ["never attributed to a unit"],
    "the source's terms": [N.TERMS_CODE],
    "OSM network, the real model is CEII": ["OpenStreetMap", "CEII and must never be requested"],
    "inferred inputs and how provenance shows it": ["Inferred inputs", "provenance.inferred"],
    "MEC per BAA": ["MEC per BAA"],
    "WEIM is RT only": ["WEIM is real time only"],
    "WEIM-only nodes at $0 in DAM": ["WEIM-only nodes show $0 in day-ahead files"],
    "GMT with HE25": ["OASIS times are GMT", "HE25"],
    "OASIS keeps a window, not the history": ["rolling window of past days", "keep the files you download"],
    "credit CAISO": ["Credit the California ISO", N.CREDIT],
    "no copying or republishing": ["except as authorized", "never redistribute the files or their rows"],
    "no benchmarking or competitive use": ["No benchmarking, monitoring or competitive use"],
    "four components including GHG": ["greenhouse gas", "MGHG"],
    "no fetch: the user's own files": ["No op here fetches anything", "chatlmp caiso import",
                                       "CHATLMP_CAISO_FILES"],
    "what no op names": ["No op names the marginal or price-setting unit"],
    "how CAISO differs from a system lambda": ["A system lambda", "not like-for-like"],
    "hour-ending to UTC": ["hour-ending N Pacific"],
}


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", t)


def _squeezed(t: str) -> str:
    """Text with no whitespace: argparse wraps an op's summary, and can break a line after a hyphen."""
    return re.sub(r"\s+", "", t)


def test_every_fact_is_in_the_guide_verbatim():
    guide = _norm(GUIDE.read_text())
    missing = [k for k, v in N.FACTS.items() if _norm(v) not in guide]
    assert not missing, missing


@pytest.mark.parametrize("row,phrases", MANDATORY.items(), ids=list(MANDATORY))
def test_the_design_rows_are_stated_in_the_guide(row, phrases):
    guide = GUIDE.read_text().lower()
    for p in phrases:
        assert p.lower() in guide, f"{row}: {p!r}"


@pytest.fixture(scope="module")
def helps():
    code = r"""
import json, io, contextlib
from chatlmp.agent.cli import main
from chatlmp.agent.ops import registry
out = {}
for n in sorted(registry()):
    if n.startswith(("markets.", "caiso.")):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            main([*n.split("."), "--help"])
        out[n] = buf.getvalue()
print(json.dumps(out))
"""
    root = H.fresh("docs-help")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       env=H.environment(root / "a", root / "r"), cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("op", list(N.OPS))
def test_each_caiso_ops_help_carries_its_facts(helps, op):
    text = _norm(helps[op])
    for fact in N.facts(N.OPS[op]):
        assert _norm(fact) in text, (op, fact[:60])


@pytest.mark.parametrize("op,fact_ids", [(n, ids) for n, ids in N.GENERIC.items()])
def test_each_generic_ops_help_leads_with_the_caiso_facts_it_needs(helps, op, fact_ids):
    """Through the hooks: the op's own facts in order, whole, up to the shared budget, then the pointer to the guide."""
    text = _squeezed(helps[op])
    assert _squeezed(f"for caiso: {N.NEXT[0]}") in text
    assert _squeezed("For caiso:") in text
    facts = N.facts(fact_ids)
    assert _squeezed(facts[0]) in text, (op, facts[0][:60])
    shown = [f for f in facts if _squeezed(f) in text]
    assert shown == facts[: len(shown)], (op, "shown out of order")
    if len(shown) < len(facts):
        assert _squeezed("markets guide --market caiso") in text, op


@pytest.mark.parametrize("op", list(N.GENERIC))
def test_each_generic_ops_help_carries_the_shared_statements_and_does_not_repeat_them(helps, op):
    """The shared package puts its statements for every market in every `markets.*` op's help; CAISO adds only its own."""
    text = _norm(helps[op])
    # the shared statements are the first lines of `next`, which argparse does not wrap
    missing = [k for k, s in SHARED.items() if _norm(s) not in text]
    assert not missing, (op, missing)
    assert not {"masked", "network"} & set(N.GENERIC[op])
    assert _norm(N.FACTS["masked"]) not in text and _norm(N.FACTS["network"]) not in text


def test_the_caiso_help_states_the_design_rows(helps):
    """Everything an agent must be told, in the help an agent reads: every `caiso.*` op carries all of it."""
    joined = helps["caiso.ir"].lower()
    missing = [(r, p) for r, ps in MANDATORY.items() for p in ps if p.lower() not in _norm(joined)]
    assert not missing, missing


def test_every_caiso_result_says_it_and_its_provenance_says_what_is_inferred():
    """Each read op's result carries every fact, what was inferred, and the credit line CAISO's terms ask for."""
    root = H.fresh("docs-result")
    archive = CW.build_archive(root / "archive")
    for args, op in ((["caiso", "footprint", "--on", "2026-11-01"], "caiso.footprint"),
                     (["caiso", "ghg", "--start", "2026-10-01", "--days", "1"], "caiso.ghg"),
                     (["caiso", "ir", "--start", "2026-11-01", "--days", "1"], "caiso.ir"),
                     (["caiso", "files"], "caiso.files")):
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, timeout=180,
                           stdin=subprocess.DEVNULL, env=H.environment(archive, root / "res"), cwd=H.ROOT)
        assert p.returncode == 0, (op, p.stderr[-1500:])
        doc = json.loads(p.stdout)
        assert doc["provenance"]["must_know"] == N.FACTS and "must_know" not in doc, op
        assert "inferred" in doc["provenance"], op
        assert doc["provenance"]["credit"] == N.CREDIT == "Source: California ISO (OASIS)", op


def test_the_skill_recipe_names_what_matters():
    t = RECIPE.read_text()
    for needle in ("--market caiso", "caiso footprint", "caiso ghg", "caiso ir", "masked", "CEII", "Credit the California ISO", "MCE"):
        assert needle.lower() in t.lower(), needle
    assert "SKILL.md" in t and "must not edit" in t  # says why it lives here


KNOWN = {"C1": {"role": "WEIM", "edam_entry": "2026-10-01"}, "C2": {"factor": 0.45},
         "C3": {"credit": N.CREDIT}, "C4": {"code": N.TERMS_CODE}}


def _resolve(doc, path):
    segs = path.split(".")
    v = doc
    for s in segs:
        v = v[int(s)] if isinstance(v, list) else v[s]
    return v


def test_the_benchmark_tasks_are_valid_and_their_truth_runs():
    doc = yaml.safe_load(TASKS.read_text())
    assert doc["version"] == 1 and 2 <= len(doc["tasks"]) <= 4 and doc["system"]
    ids = [t["id"] for t in doc["tasks"]]
    assert len(set(ids)) == len(ids)
    root = H.fresh("docs-bench")
    for t in doc["tasks"]:
        assert t["tier"] == "basic" and t["prompt"] and t["answer"] and t["truth"] and t["expect"]
        outs = {}
        for step in t["truth"]:
            p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True,
                               timeout=180, stdin=subprocess.DEVNULL, env=H.environment(root / "a", root / "r"), cwd=H.ROOT)
            assert p.returncode == 0, (t["id"], p.stdout[-500:], p.stderr[-500:])
            outs[step["name"]] = json.loads(p.stdout)
        for k, spec in t["expect"].items():
            assert _resolve(outs, spec["path"]) == KNOWN[t["id"]][k], (t["id"], k)


DOC_TASKS = H.ROOT / "bench" / "tasks-caiso-docs.yaml"


def _cli(root, *argv, archive=None):
    return subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *argv], capture_output=True, text=True, timeout=180,
                          stdin=subprocess.DEVNULL, env=H.environment(archive or root / "archive", root / "res"), cwd=H.ROOT)


@pytest.fixture(scope="module")
def marked():
    root = H.fresh("docs-marked")
    return root, CW.build_archive(root / "archive", e2=True, pre_edam=True)


def test_the_documentation_tasks_are_valid_and_their_truth_runs_on_the_world(marked):
    """Each needs an explanation or a refusal; a `value` is the honest answer, a `path` is read from the CLI on the world."""
    root, archive = marked
    doc = yaml.safe_load(DOC_TASKS.read_text())
    assert doc["version"] == 1 and doc["system"] and [t["id"] for t in doc["tasks"]] == ["C5", "C6", "C7"]
    for t in doc["tasks"]:
        assert t["prompt"] and t["answer"] and t["truth"] and t["expect"]
        outs = {}
        for step in t["truth"]:
            p = _cli(root, *step["argv"], archive=archive)
            assert p.returncode == 0, (t["id"], p.stdout[-500:], p.stderr[-500:])
            outs[step["name"]] = json.loads(p.stdout)
        for k, spec in t["expect"].items():
            assert ("value" in spec) != ("path" in spec), (t["id"], k)
            if "path" in spec:
                assert isinstance(_resolve(outs, spec["path"]), float | int), (t["id"], k)
            assert f"{k}=" in t["answer"], (t["id"], k)


def test_c6s_day_mean_is_the_areas_own(marked):
    """C6's expected figure is the BAA's average, not the all-location `day_range.energy.mean` next to it in the result."""
    root, archive = marked
    doc = json.loads(_cli(root, "markets", "decompose", "--market", "caiso", "--day", "2026-10-02", archive=archive).stdout)
    ciso = next(s["energy"] for s in doc["energy_series"] if s["area"] == "CISO")
    want = next(t for t in yaml.safe_load(DOC_TASKS.read_text())["tasks"] if t["id"] == "C6")["expect"]["energy_above_day_mean"]
    assert ciso[4] - sum(ciso) / len(ciso) == pytest.approx(want["value"], abs=want["tol"])


CAISO_READS = {"caiso.footprint": ["--on", "2026-11-01"], "caiso.ghg": ["--start", "2026-10-02", "--days", "1"],
               "caiso.ir": ["--start", "2026-11-01", "--days", "1"]}


def _read(root, archive, op, *more):
    p = _cli(root, *op.split("."), *CAISO_READS[op], *more, archive=archive)
    assert p.returncode == 0, (op, p.stdout[-500:], p.stderr[-500:])
    return json.loads(p.stdout), p.stdout


def test_the_mark_changes_the_answer_and_never_the_static_statements():
    from chatlmp_caiso.backcast.provider import CaisoData
    from chatlmp_markets.data import SYNTHETIC_FILE

    root = H.fresh("docs-mark-unit")
    data = CaisoData(root=root, results=root / "r")
    assert data.synthetic_mark("prices") is None
    before = {op: list(data.notes(op)) for op in N.GENERIC}
    (root / SYNTHETIC_FILE).write_text("invented\n")
    assert data.synthetic_mark("prices") == "invented" and data.synthetic_mark("params") is None
    assert {op: list(data.notes(op)) for op in N.GENERIC} == before, "help and the guide must not depend on the archive"


@pytest.mark.parametrize("op", ["markets.decompose", "markets.constraints", *CAISO_READS])
def test_a_marked_archive_says_so_first_and_in_provenance(marked, op):
    root, archive = marked
    if op in CAISO_READS:
        doc, _ = _read(root, archive, op)
    else:
        p = _cli(root, *op.split("."), "--market", "caiso", "--day", "2026-10-02", archive=archive)
        assert p.returncode == 0, p.stderr[-500:]
        doc = json.loads(p.stdout)
    assert list(doc)[2] == "synthetic" and "not real CAISO numbers" in doc["synthetic"], (op, list(doc)[:5])
    assert doc["provenance"]["synthetic"] is True and doc["provenance"]["basis"] == "synthetic", op
    assert "not real CAISO numbers" in doc["provenance"]["synthetic_reason"], op


def test_the_fixtures_mark_themselves_through_the_shared_file(tmp_path):
    from chatlmp_markets.data import SYNTHETIC_FILE, archive_mark

    import synthetic_caiso as SC

    SC.write_prices(tmp_path, SC.energy_world())
    assert archive_mark(tmp_path, "prices") == SC.SYNTHETIC_REASON and (tmp_path / SYNTHETIC_FILE).is_file()


def test_the_real_tables_stay_unmarked_beside_an_invented_archive(marked):
    root, archive = marked
    params = json.loads(_cli(root, "markets", "params", "--market", "caiso", "--at", "2026-11-01", "--prefix", "ir.deployment_factor", archive=archive).stdout)
    assert "synthetic" not in params and params["provenance"]["synthetic"] is False, "the parameters are cited documents, not the files"


def test_the_footprint_is_marked_only_for_the_list_it_read(marked):
    """Before any archived pricing-node list it reads only the tables; with one, the mark says what the list was."""
    root, archive = marked
    tables = json.loads(_cli(root, "caiso", "footprint", "--on", "2026-10-15", archive=archive).stdout)
    assert tables["atl_check"] is None and "synthetic" not in tables and tables["provenance"]["synthetic"] is False
    assert tables["provenance"]["basis"] != "synthetic"
    checked, _ = _read(root, archive, "caiso.footprint")
    assert checked["atl_check"] is not None and any("only `atl_check` read" in n for n in checked["notes"])


@pytest.mark.parametrize("op", CAISO_READS)
def test_a_new_mark_is_a_new_run(op):
    from chatlmp_markets.data import SYNTHETIC_FILE

    root = H.fresh("docs-new-mark")
    archive = CW.build_archive(root / "archive", mark_synthetic=False)
    unmarked, _ = _read(root, archive, op)
    (archive / SYNTHETIC_FILE).write_text("invented after the first read\n")
    fresh, _ = _read(root, archive, op)
    assert unmarked["provenance"]["run"] != fresh["provenance"]["run"], "a stored answer must not outlive a new mark"
    assert fresh["provenance"]["synthetic"] is True and not fresh["provenance"]["cached"]


@pytest.mark.parametrize("op", CAISO_READS)
def test_notes_lead_each_caiso_result(marked, op):
    """Measured on the bytes printed, as the shared field-order test does for the generic ops: a `head -c` that keeps the start
    keeps every must-read field and no array of rows."""
    from chatlmp_markets.commands.common import READ_FIRST

    root, archive = marked
    doc, text = _read(root, archive, op)
    lead = [k for k in READ_FIRST if k in doc]
    assert {"synthetic", "notes", "market_notes"} <= set(lead), (op, list(doc))
    assert list(doc)[:2 + len(lead)] == ["command", "schema_version", *lead], (op, list(doc))
    arrays = [k for k, v in doc.items() if k not in ("provenance", "market_notes") and v and isinstance(v, (list, dict)) and
              (isinstance(v, dict) or isinstance(v[0], dict))]
    assert arrays, op
    first_array = min(text.index(f'"{k}": ') for k in arrays)
    assert all(text.index(f'"{k}": ') < first_array for k in lead), op


def test_a_caiso_job_reread_keeps_the_order(marked):
    root, archive = marked
    # a window no other test here asks for: a finished run's hash answers from the store, with no new job
    job = json.loads(_cli(root, "caiso", "ghg", "--start", "2026-10-01", "--days", "2", "--detach", archive=archive).stdout)["job"]
    assert _cli(root, "jobs", "wait", job, archive=archive).returncode == 0
    doc = json.loads(_cli(root, "jobs", "results", job, archive=archive).stdout)
    assert list(doc)[2] == "synthetic" and list(doc).index("notes") < list(doc).index("areas"), list(doc)


def test_an_unmarked_archive_never_says_it():
    root = H.fresh("docs-unmarked")
    archive = CW.build_archive(root / "archive", mark_synthetic=False)
    dec = json.loads(_cli(root, "markets", "decompose", "--market", "caiso", "--day", "2026-10-02", archive=archive).stdout)
    assert "synthetic" not in dec and dec["provenance"]["synthetic"] is False and dec["provenance"]["basis"] != "synthetic"
    assert not any("invented test data" in x for x in [*dec["issues"], *dec["market_notes"]])
    for op in CAISO_READS:
        doc, _ = _read(root, archive, op)
        assert "synthetic" not in doc and doc["provenance"]["synthetic"] is False and doc["provenance"]["basis"] != "synthetic", op


def test_the_guide_says_how_invented_data_shows():
    guide = _norm(GUIDE.read_text())
    for needle in ("`provenance.synthetic`", "`provenance.basis`", "a `synthetic` field leads", "never present or quote"):
        assert needle in guide, needle


def test_the_page_takes_its_checks_and_bars_from_the_verifier():
    """Every check name and bar the page prints is the shared verifier's own (`schema.CHECKS`, `schema.BARS`), so the
    page cannot promise a weaker bar than the code holds; its results are the committed `verification.json`'s, and
    the labels it lists are the verifier's."""
    from chatlmp_markets.verify.schema import BARS, CHECKS, MATCHED, VERIFIED

    page = H.ROOT.parents[1] / "docs" / "markets" / "caiso.md"
    if not page.is_file():
        pytest.skip("the docs page is not in this tree")
    text = page.read_text()
    doc = json.loads((H.ROOT / "verification.json").read_text())
    words = {"pass": "**passes**", "fail": "**fails**", "not_measured": "not measured", "reported": "reported"}
    rows = {cid: (name, bar, release) for cid, name, bar, release in
            re.findall(r"^\| (N\d|G\d|L\d|S\d|P\d) ([^|]*) \| ([^|]*) \| ([^|]*) \|$", text, re.M)}
    assert set(rows) == set(CHECKS), sorted(rows)
    for cid in CHECKS:
        name, bar, release = rows[cid]
        assert name == CHECKS[cid] and bar == BARS[cid], (cid, name, bar)
        assert release.strip().startswith(words[doc["checks"][cid]["status"]]), (cid, release)
    matched = ", ".join(MATCHED[:-1]) + " and " + MATCHED[-1]
    added = ", ".join(c for c in VERIFIED if c not in MATCHED)
    assert f'"Matched" needs {matched}' in _norm(text) and f'"verified" adds {added.rsplit(", ", 1)[0]} and P1' in _norm(text)


def test_no_figure_measured_on_real_files_is_published():
    """No ISO-price-derived or real-file-derived figure ships: the guide, AGENTS.md and the docs page say E0 is a reading
    check of published files and quote no count, price or result from a real OASIS day."""
    from chatlmp_caiso.backcast import ladder as L

    page = H.ROOT.parents[1] / "docs" / "markets" / "caiso.md"
    texts = {"guide": _norm(GUIDE.read_text()), "AGENTS.md": _norm((H.ROOT / "AGENTS.md").read_text())}
    if page.is_file():
        texts["docs/markets/caiso.md"] = _norm(page.read_text())
    assert not hasattr(L, "REAL_E0"), "real-day figures belong to the user's own runs, not the package"
    for name, text in texts.items():  # no count of any size: the only grouped figures are the tariff's price caps
        counts = re.findall(r"(?<![$\d,])\d{1,3}(?:,\d{3})+", text)
        assert not counts, (name, counts)
    for name in ("guide", "AGENTS.md"):
        assert "a reading check of published files, not a comparison with a computed price" in texts[name], name


def test_the_guide_says_how_to_install_caiso_with_its_dependencies():
    """The guide an installed package prints (`markets guide --market caiso`) says how to install it: the core and
    chatlmp-markets are workspace members of the same repository, and nothing else is needed."""
    import tomllib

    guide = _norm(GUIDE.read_text())
    assert "## Installing" in GUIDE.read_text()
    for needle in ("`chatlmp-markets`", "uv sync --package chatlmp-caiso", "chatlmp markets list"):
        assert needle in guide, needle
    project = tomllib.loads((H.ROOT / "pyproject.toml").read_text())
    assert project["tool"]["uv"]["sources"] == {"chatlmp": {"workspace": True}, "chatlmp-markets": {"workspace": True}}
    assert not any("recorder" in d for d in project["project"]["dependencies"])
    assert "recorder" not in guide.lower()


def test_a_wheel_carries_the_guide():
    import tomllib

    build = tomllib.loads((H.ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert build["force-include"]["docs/guide/caiso.md"] == "chatlmp_caiso/docs/guide/caiso.md"
    assert GUIDE.is_file()


def test_a_dropped_day_ahead_node_is_named(marked):
    root, archive = marked
    dec = json.loads(_cli(root, "markets", "decompose", "--market", "caiso", "--day", "2026-10-02", "--location", "AZPS_SYN_1", archive=archive).stdout)
    assert dec["locations"] == []
    assert any("WEIM-only" in x and "AZPS_SYN_1" in x for x in dec["issues"]), dec["issues"]


def test_decomposes_help_says_how_to_find_an_hour(helps):
    assert "counts from 0" in _norm(helps["markets.decompose"]) and "hour-ending 17" in _norm(helps["markets.decompose"])
    assert "counts from 0" not in _norm(helps["markets.constraints"])


def test_the_missing_registry_says_where_a_node_is_answered(marked):
    root, archive = marked
    p = _cli(root, "markets", "nodes", "--market", "caiso", archive=archive)
    assert p.returncode == 4
    message = json.loads(p.stdout)["error"]["message"]
    assert "node registry" in message and "markets decompose --location" in message
