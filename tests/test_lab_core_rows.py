"""docs/approximations.json holds the core's lab rows and nothing else: the rows `python -m chatlmp.lab` measures on the
public cases (`lab.__main__.core_rows`). The file sets every session's defaults and ships in the wheel, so each row in
it must be one a public checkout can re-measure; a plug-in keeps the rows it measures (`Plugin.lab_rows`) in its own
copy. Nothing here solves anything."""
import json
from pathlib import Path

from chatlmp.lab.__main__ import core_rows

ROOT = Path(__file__).resolve().parents[1]

# A row function that writes its rows under other ids than its LabRow's, or measures a case its arguments do not name.
OUTPUTS = {"n1_shortlist": ("n1_ac_shortlist", "n1_parallel", "ac_qstart")}
CASES = {"ac_controls": "psse-sample", "scopf_cg": "texas2k", "scopf_cg_penalty": "texas2k"}


def _lab() -> dict:
    return json.loads((ROOT / "docs" / "approximations.json").read_text())


def _core_pairs() -> set[tuple[str, str]]:
    """The (id, case) of every row the core's lab writes."""
    out = set()
    for r in core_rows(False, 7):
        case = CASES.get(r.id) or (r.args[0] if r.args else None)
        assert isinstance(case, str), f"{r.id}: its arguments name no case; add the case it measures to CASES"
        out |= {(i, case) for i in OUTPUTS.get(r.id, (r.id,))}
    return out


def test_the_committed_rows_are_the_cores():
    have = [(r["id"], r["case"]) for r in _lab()["experiments"]]
    assert len(have) == len(set(have)), "a row is in the file twice"
    want = _core_pairs()
    extra, missing = sorted(set(have) - want), sorted(want - set(have))
    assert not extra, f"rows the core's lab does not measure (a plug-in's rows go in its own copy): {extra}"
    assert not missing, f"core rows missing: re-run `uv run python -m chatlmp.lab` (or `--only`): {missing}"


def test_every_row_measures_the_core_alone():
    rows = _lab()["experiments"]
    assert {r.get("engine_package") for r in rows} == {"chatlmp"}
    assert all("+" not in r["engine_source"] for r in rows)  # a plug-in's row adds its package's hash


def test_the_shortcuts_are_the_rows():
    lab = _lab()
    assert set(lab["shortcuts"]) == {r["id"] for r in lab["experiments"]}


def test_the_lab_lists_an_item_without_a_setting_only_once_measured(monkeypatch):
    """An informational item (no setting) with no result would show as measured and kept off, with nothing measured."""
    from chatlmp import approx

    monkeypatch.setattr(approx, "lab_results", lambda: {"shortcuts": {"dc_lodf_n1": {"adopted": True}}})
    view = {c["id"]: c for c in approx.catalogue_view(approx.ApproxSettings())}
    assert view["dc_lodf_n1"]["active"] and "n1_parallel" not in view
    assert {i["id"] for i in approx.CATALOGUE if i["setting"]} | {"dc_lodf_n1"} == set(view)
