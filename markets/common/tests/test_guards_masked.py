"""The masked-offer guard of the node matcher: masked offer codes never feed placement,
through a target, a name, an anchor or a curated row, and a masked label is refused whatever exact spelling an adapter
gives it. Every case here only refuses more: nothing makes it easier to tell whose offer a masked one is. Each test
failed before its fix."""
from __future__ import annotations

import pytest

from chatlmp_markets.nodes import matcher as M

SITE = [M.Site(1, -97.0, 31.0, (138.0,), {"CEDAR": "osm"}, "Cedar")]
MASKED = (r"\d{8}",)


@pytest.mark.parametrize("origin", ["masked", "masked_bid", "Masked-Offer", "pjm_masked_offers"])
def test_any_masked_origin_is_refused_not_only_the_exact_label(origin):
    """Only the exact origin 'masked_offer' was refused: an adapter that wrote 'masked_bid' fed the matcher."""
    with pytest.raises(M.MaskedCodeError, match="masked"):
        M.Matcher([M.Target("X1", {"X1": "code"}, origin=origin)], SITE, config=M.MatchConfig(masked_patterns=()))


def test_a_matcher_with_no_declared_masked_patterns_is_refused():
    """The scenario: a new adapter that left `masked_patterns` at its empty default ran with the pattern
    guard open, and a masked code of origin 'published' (here SPP's shape) was placed. Undeclared is now refused;
    `()` states a market that publishes no masked codes."""
    with pytest.raises(M.MaskedCodeError, match="undeclared"):
        M.Matcher([M.Target("1_ABC123", {"1_ABC123": "code"})], SITE)  # an invented code of SPP's shape
    M.Matcher([M.Target("CEDAR", {"CEDAR": "code"})], SITE, config=M.MatchConfig(masked_patterns=()))
    with pytest.raises(M.MaskedCodeError, match="pattern"):
        M.Matcher([M.Target("1_ABC123")], SITE, config=M.MatchConfig(masked_patterns=(r"\d_[0-9A-F]{6}",)))


def test_a_name_from_any_masked_source_is_refused():
    with pytest.raises(M.MaskedCodeError, match="masked source"):
        M.guard([M.Target("CEDAR", {"CEDAR": "pjm-masked-bids"})])


@pytest.mark.parametrize("anchor", [
    M.Anchor("CEDAR", "position", -97.0, 31.0, source="masked_offer:991"),       # evidence drawn from a masked file
    M.Anchor("CEDAR", "site", site=1, source="Masked bids (SC)"),                 # in any spelling
    M.Anchor("12345678", "position", -97.0, 31.0, source="eia860"),               # a masked code as the target
])
def test_anchors_are_guarded_in_the_matcher(anchor):
    """Anchors were never guarded: a position taken from a masked offer, or one keyed by a masked code, located
    a target."""
    with pytest.raises(M.MaskedCodeError):
        M.Matcher([M.Target("CEDAR", {"CEDAR": "code"})], SITE, anchors=[anchor],
                  config=M.MatchConfig(masked_patterns=MASKED))


def test_anchors_are_guarded_in_the_anchor_step():
    a = M.Anchor("CEDAR", "position", -97.0, 31.0, source="masked_offer:991")
    with pytest.raises(M.MaskedCodeError):
        M.place_anchored({"CEDAR": M.Target("CEDAR")}, SITE, [a], {})


def test_the_research_step_is_guarded():
    """`locate_research` never called the guard."""
    a = M.Anchor("CEDAR", "site", site=1, source="masked_offer:991")
    with pytest.raises(M.MaskedCodeError):
        M.locate_research(SITE, [a], {}, ["CEDAR"])
    with pytest.raises(M.MaskedCodeError):
        M.locate_research(SITE, [M.Anchor("12345678", "site", site=1, source="research")], {}, ["12345678"],
                          masked=MASKED)


def test_curated_rows_on_a_masked_code_are_refused():
    """`apply` never called the guard: a curated row could place a masked code."""
    row = M.Placement("12345678", 1, -97.0, 31.0, "curated")
    with pytest.raises(M.MaskedCodeError):
        M.apply({}, {"12345678": row}, ["12345678"], masked=MASKED)


def test_published_targets_and_anchors_still_pass():
    a = M.Anchor("CEDAR", "position", -97.0, 31.0, source="eia860", detail="plant 4410")
    M.Matcher([M.Target("CEDAR", {"CEDAR": "code"})], SITE, anchors=[a], config=M.MatchConfig(masked_patterns=MASKED))
    got = M.place_anchored({"CEDAR": M.Target("CEDAR")}, SITE, [a], {}, masked=MASKED)
    assert set(got) == {"CEDAR"}
