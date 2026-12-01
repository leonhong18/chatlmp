"""The shared release cases (`chatlmp_markets.release.cases`), on the invented asset `toy` (`fixtures/release_toy.py`:
a four-bus case written at test time, every figure made up; no real asset, no network): found where `case_dir` looks,
available or refused with how to get them, the notice with and without a `verification.json` at the asset's top (where
the packer puts it), the files a reload watches, a load with studio costs and the packed terms kept, and the
missing-case error the core's loader raises."""
from __future__ import annotations

import json

import pytest

import release_toy as T
from chatlmp_markets import release
from chatlmp_markets import testing as kit
from chatlmp_markets.release.cases import (AC_CAVEAT, ReleaseCase, built, market_cases, verification_line,
                                           with_ac_caveat)


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data folder of its own, as the release reads it (`config.DATA`, read when called)."""
    from chatlmp import config

    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setattr(config, "DATA", root)
    return root


def _case(cid: str) -> ReleaseCase:
    return next(c for c in T.CASES if c.id == cid)


# ---- the pair a market declares --------------------------------------------------------------------------------------
def test_market_cases_makes_the_dc_slice_and_the_ac_capable_case():
    dc, ac = T.CASES
    assert (dc.id, ac.id) == ("toy-osm", "toy-ac-osm")
    assert dc.title.endswith("DC slice") and ac.title.endswith("AC-capable") and dc.description and ac.description
    assert all(c.reconstructed is True and c.asset == "toy" and c.terms == T.TERMS for c in T.CASES)
    west = market_cases("spp", name="spp-west", terms="t", dc=("a", "b"), ac=("c", "d"))
    assert [c.id for c in west] == ["spp-west-osm", "spp-west-ac-osm"] and {c.asset for c in west} == {"spp"}
    assert west[0].market == "SPP" and west[0].docs == "docs/markets/spp.md"  # the release's name, the market's page


def test_built_gives_one_check_per_case_that_follows_the_files(data):
    checks = built(T.CASES)
    assert set(checks) == {"toy-osm", "toy-ac-osm"} and not any(f() for f in checks.values())
    T.write_asset(data)
    assert all(f() for f in checks.values())


# ---- available, and how to get it when not ---------------------------------------------------------------------------
@pytest.mark.parametrize("cid", sorted(T.CASE_FOLDERS))
def test_with_no_asset_the_case_is_unavailable_and_says_how_to_get_it(data, cid):
    c = _case(cid)
    ok, why = c.available()
    assert ok is False and c.folder() is None and c.sources() == []
    assert f"no TOY network release is unpacked in the data directory ({data / 'markets'})" in why, why
    # the release is not published: fetch is named as refusing, never as a working path
    assert ("the network data release is not published yet, so `chatlmp markets fetch toy` refuses until its pin is "
            f"filled in ({T.FETCH_NOTE})") in why, why
    assert (f"a local `{release.layout.build_command('toy')}` needs a power GeoPackage this repository cannot yet "
            "make from public OpenStreetMap data alone") in why, why
    assert why.endswith("(docs/markets/toy.md)"), why
    plain = ReleaseCase(cid, "t", "d", asset="toy", terms="t")  # no note: the fetch command alone
    assert "`chatlmp markets fetch toy` refuses until its pin is filled in; a local" in plain.available()[1]


def test_the_build_command_is_the_assets_own():
    """Each asset's reason gives the arguments its builds take: one inputs YAML for an East or West asset, one per build
    for SPP's, and the ERCOT builder's own (an .osm.pbf or a GeoPackage, the Texas outline only)."""
    from chatlmp_markets.release.layout import build_command

    pjm = ReleaseCase("pjm-osm", "t", "d", asset="pjm", terms="t")
    assert "`chatlmp markets build pjm --source <OpenStreetMap power GeoPackage> --inputs <east inputs.yaml>`" in pjm.fix()
    assert build_command("caiso").endswith("--inputs <west inputs.yaml>")
    assert build_command("spp").endswith("--inputs east=<east inputs.yaml> --inputs west=<west inputs.yaml>")
    ercot = build_command("ercot")
    assert ".osm.pbf" in ercot and "texas.wkb" in ercot and "inputs.yaml" not in ercot


def test_once_the_release_is_published_the_reason_says_to_fetch(data, monkeypatch):
    from chatlmp_markets.release import cases as RC

    monkeypatch.setattr(RC, "released", lambda asset: asset == "toy")
    why = _case("toy-osm").available()[1]
    assert f"run `chatlmp markets fetch toy` ({T.FETCH_NOTE}); or a local `chatlmp markets build toy" in why, why
    assert "not published" not in why, why


def test_a_folder_missing_its_files_names_what_is_missing(data):
    root = T.write_asset(data)
    (root / T.CASE_FOLDERS["toy-ac-osm"] / "case.npz").unlink()
    ok, why = _case("toy-ac-osm").available()
    assert not ok and f"{root / T.CASE_FOLDERS['toy-ac-osm']} has no case.npz: " in why, why
    (root / T.CASE_FOLDERS["toy-ac-osm"] / "case.json").unlink()
    assert "has no case.npz or case.json: " in _case("toy-ac-osm").available()[1]
    assert _case("toy-osm").available() == (True, "")


@pytest.mark.parametrize("cid", sorted(T.CASE_FOLDERS))
def test_a_missing_case_raises_what_the_cores_loader_raises(data, cid):
    """`load()` with no files raises the core's own missing-case error: a FileNotFoundError (the API answers it with
    404, the case readers catch it as an OSError) worded as `chatlmp.cases.load_case` words it."""
    c = _case(cid)
    with pytest.raises(FileNotFoundError) as e:
        c.load()
    assert str(e.value) == f"case {cid!r} unavailable: {c.available()[1]}"


# ---- found where the release puts it, read, loaded ------------------------------------------------------------------
def test_the_case_is_found_in_the_unpacked_asset_and_conforms(data):
    root = T.write_asset(data)
    for cid, rel in T.CASE_FOLDERS.items():
        c = _case(cid)
        assert c.folder() == release.case_dir(cid) == root / rel
        assert c.available() == (True, "")
        assert c.sources() == [root / rel / "case.npz", root / rel / "case.json"]
        assert kit.check_case_provider(c) == []


def test_the_sources_name_the_verification_file_once_there_is_one(data):
    root = T.write_asset(data, verification={"summary": "invented summary"})
    for cid in T.CASE_FOLDERS:  # the asset's one verification is both cases'
        assert _case(cid).sources()[-1] == root / "verification.json"
    (root / "verification.json").unlink()
    assert [p.name for p in _case("toy-ac-osm").sources()] == ["case.npz", "case.json"]


def test_a_loaded_case_carries_the_notice_the_terms_and_its_source(data):
    T.write_asset(data)
    case = _case("toy-osm").load()
    assert case.id == "toy-osm" and case.nb == 4
    assert case.meta["notice"] == _case("toy-osm").notice
    assert case.meta["terms"] == T.TERMS and case.meta["source"] == "toy network release: toy"
    assert case.meta.get("costs") is None and case.gencost is not None  # the case's own costs stay


def test_the_packed_terms_are_kept_and_the_markets_text_follows(data):
    """A packed case's `meta.terms` (the ODbL's address, the extract's date and the share-alike offer, `packer.case_terms`)
    survive the load: the market's own text is appended, never put in their place."""
    from chatlmp_markets.release.cases import with_terms
    from chatlmp_markets.release.packer import case_terms

    packed = case_terms("2026-01-01")
    T.write_asset(data, terms=packed)
    for cid in T.CASE_FOLDERS:
        terms = _case(cid).load().meta["terms"]
        assert terms == f"{packed} {T.TERMS}" and "opendatacommons.org/licenses/odbl" in terms and "2026-01-01" in terms
        assert "offer the adapted database under the ODbL" in terms
    assert with_terms(None, "m") == with_terms("", "m") == "m" and with_terms("p m", "m") == "p m"


def test_a_case_with_no_costs_gets_the_studio_costs(data):
    T.write_asset(data)
    case = _case("toy-ac-osm").load()
    assert case.meta["costs"] == "studio" and "studio" in case.meta["cost_models"]
    assert case.gencost is case.meta["cost_models"]["studio"] and len(case.gencost) == case.ng


# ---- the notice and its verification line ----------------------------------------------------------------------------
def test_the_notice_is_the_releases_and_not_measured_without_a_verification(data):
    T.write_asset(data)
    for c in T.CASES:
        assert c.notice == f"{release.notice('toy')} Verification: not measured."
    assert "ATTRIBUTION.md" in release.notice("toy") and "Not toy's model and not endorsed by toy" in \
        release.notice("toy")
    # with no asset at all the notice still reads (the lists show it for a case that is not built)
    (data / "markets" / "toy" / "asset.json").unlink()
    assert _case("toy-osm").folder() is None
    assert _case("toy-osm").notice == f"{release.notice('toy')} Verification: not measured."


@pytest.mark.parametrize("doc, line", [
    ({"summary": "2 of 6 checks measured (invented)"}, "Verification: 2 of 6 checks measured (invented)."),
    ({"summary": "ends with its own period."}, "Verification: ends with its own period."),
    ({"labels": {"label": "not matched", "blocking": ["G1", "L1"]}}, "Verification: not matched (blocking: G1, L1)."),
    ({"labels": {"label": "matched", "blocking": []}}, "Verification: matched."),
    ({"summary": "", "labels": {"label": "not matched"}}, "Verification: not matched."),
    ({"summary": "wins", "labels": {"label": "not matched", "blocking": ["G1"]}}, "Verification: wins."),
    ({"labels": {"blocking": ["G1"]}}, "Verification: see verification.json."),
    ({"labels": {"label": "not matched"}, "label_meaning": "Matched means consistent with its inputs (invented)"},
     "Verification: not matched. Matched means consistent with its inputs (invented)."),
    ({"market": "other", "summary": "another market's"}, "Verification: not measured."),
    # an unreadable or non-object file counts as none (the shared reader, chatlmp_markets.verify.reader)
    ("{not json", "Verification: not measured."),
    ("[1, 2]", "Verification: not measured."),
])
def test_the_assets_verification_is_one_line_of_its_notice(data, doc, line):
    root = T.write_asset(data, verification=doc)
    assert verification_line("toy", root) == line
    for cid in T.CASE_FOLDERS:  # the verification at the asset's top is the market's: both cases quote it
        assert _case(cid).notice == f"{release.notice('toy')} {line}"
        assert _case(cid).load().meta["notice"] == _case(cid).notice


def test_a_verification_in_a_case_folder_is_not_the_assets(data):
    """The packer writes the asset's verification at its top; a file in a case folder is no asset's, and is not
    quoted."""
    root = T.write_asset(data)
    (root / T.CASE_FOLDERS["toy-osm"] / "verification.json").write_text(json.dumps({"summary": "not the asset's"}))
    assert _case("toy-osm").notice.endswith("Verification: not measured.")


def test_the_users_own_verify_result_wins_over_the_packed_one(data):
    from chatlmp_markets.verify.reader import verification_path

    T.write_asset(data, verification={"summary": "packed (invented)"})
    own = verification_path("toy")
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(json.dumps({"market": "toy", "summary": "own run (invented)"}))
    try:
        for c in T.CASES:  # the user's own result is the market's, so both cases quote it (the reader says it is theirs)
            assert c.notice.endswith(" own run (invented).") and "packed (invented)" not in c.notice, c.notice
            assert c.notice.startswith(release.notice("toy")) and "Verification" in c.notice
            assert own in c.sources()
    finally:
        own.unlink()


def test_verification_line_with_no_folder_or_no_file(tmp_path):
    assert verification_line("toy") == "Verification: not measured."
    assert verification_line("toy", tmp_path) == "Verification: not measured."
    assert verification_line("toy", str(tmp_path / "absent")) == "Verification: not measured."
    (tmp_path / "verification.json").write_text(json.dumps({"summary": "from a str path"}))
    assert verification_line("toy", str(tmp_path)) == "Verification: from a str path."


def test_a_case_documented_as_not_converging_in_ac_says_so_in_its_caveats():
    # an AC failure's advice quotes the caveats that name AC (the core's dc/ac command), so the -ac case's own word
    # reaches it; a DC slice, whose title says nothing of AC, gets nothing added, and an existing caveat is kept once
    slice_caveat = "A slice: physical branches only, no equivalent branch"
    ac = with_ac_caveat([slice_caveat], "Toy · physical branches only; AC does not converge yet", "the toy network")
    assert ac == [slice_caveat, AC_CAVEAT]
    assert with_ac_caveat(ac, "Toy · physical branches only; AC does not converge yet", "") == ac
    assert with_ac_caveat([slice_caveat], "Toy · public reconstruction", "the toy network") == [slice_caveat]
    assert with_ac_caveat(None, "Toy", "an AC power flow does not converge on it yet") == [AC_CAVEAT]
