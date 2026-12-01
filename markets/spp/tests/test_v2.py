"""Interface version 2 on SPP (chatlmp-markets `markets/common/docs/interfaces.md`, "Interface version 2").

Each test holds one workaround gone: dated bands and product numbers from keys, the reference grammar, lag grammar,
markets by day through the registry, the clock, the ILC rows, the RT passes honouring DA commitments."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from chatlmp_markets import dated_keys, resolve
from chatlmp_markets.model.refs import parse_lag, references, unparsed_lags
from chatlmp_spp import market as M
from chatlmp_spp import references as R
from chatlmp_spp.tables import MissingParam, table

DAY = date(2026, 11, 7)


@pytest.fixture(scope="module")
def m():
    return M.build(DAY)


def test_one_definition_serves_days_before_the_vrl_change(m):
    """Bands are keys, so one market definition resolves on any day. A full replay before the open onsets still waits
    for those rows (KEYS.md, "Gaps"): product response times are the first to refuse."""
    with pytest.raises(MissingParam, match="reserve.response_min"):
        resolve(m, table(), date(2023, 5, 31))
    m = replace(m, products=tuple(replace(p, response_key=None) for p in m.products))
    bands = {p.id: p.bands for p in resolve(m, table(), date(2023, 5, 31)).penalty_classes}
    assert bands["operating"][0][1] == 750 and bands["regup_spin"] == ((0, 200),)
    bands = {p.id: p.bands for p in resolve(m, table(), date(2023, 6, 2)).penalty_classes}
    assert bands["operating"][0][1] == 1500 and bands["regup_spin"] == ((0, 250),)
    assert {k for _, k in m.penalty_classes[0].band_keys} <= dated_keys(m)


def test_market_on_serves_each_days_structure(plugin_set):
    from chatlmp_markets import registry

    plugin_set("chatlmp_markets.plugin", "chatlmp_spp.plugin")
    assert registry.dated("spp") is True
    assert registry.on("spp", DAY) == M.build(DAY)
    assert {a.id for a in registry.on("spp", DAY).areas} == {"SWPP", "SWPW"}


def test_every_reference_is_in_the_grammar_with_no_bare_dotted_names(m):
    uses = [u for u in references(m) if u.ref.scheme != "key"]
    assert uses, "the market names no registry or series references"
    texts = {u.text for u in references(m)}
    assert not [t for t in texts if t.startswith(("registry.", "series."))]  # the v1 spellings are gone
    assert {u.ref.scheme for u in uses} == {"registry", "series"}
    # no hub is named by the package: hubs and their members come from the user's own files
    assert not {u.text for u in references(m) if u.record == "WeightSet" and "HUB" in u.text}


def test_lags_are_in_the_grammar(m):
    assert unparsed_lags(m) == []
    assert {w.lag for w in m.weight_sets if w.lag} == {"OD-7", "latest"}
    assert parse_lag("latest") is not None


def test_the_resolver_lists_exactly_the_declared_gaps(m):
    """With nothing bound, the resolver cannot resolve the registry and published series either; with the declared data
    bound, only the declared gaps stay unresolved. KEYS.md's "Referenced keys" is this declaration now."""
    gaps = {u.text for u in R.gaps(m)}
    assert {"series:m2m.miso_shadow_price", "registry:load_distribution.swpp"} <= gaps
    from types import SimpleNamespace

    reg = SimpleNamespace(has_aggregate=lambda a: a.startswith(("reserve_zone.", "SPP", "SWPW_HUB")),
                          weights=lambda a, d: {})
    series = {f"requirement.{p}.{a}": (lambda day, **kw: {}) for p in ("regup", "uncertainty") for a in ("swpp", "swpw")}
    res = R.resolver(registry=reg, series=series)
    assert {u.text for u in res.unresolved(m, ("series", "registry"))} == gaps


def test_the_node_registry_resolves_hub_members_and_reserve_zones():
    from pathlib import Path

    from chatlmp_markets.nodes.registry import NodeRegistry
    from chatlmp_spp.data import parse, registry as RG

    fx = Path(__file__).parent / "fixtures" / "spp"
    sl = parse(fx / "SL_to_Pnode_to_Zone_with_Area.csv", "spp.sl-pnode-registry").records
    hubs = parse(fx / "Hub_Definitions.csv", "spp.hub-definitions").records
    nodes, aggs, mems = RG.to_registry(sl, hubs, as_of=date(2026, 11, 7))
    reg = NodeRegistry("spp", nodes, aggs, mems)
    res = R.resolver(registry=reg)
    assert res.known("registry:SYNHUB")
    assert res.members("registry:SYNHUB", date(2026, 11, 8)) == {"SYNPN_A": 1.0, "SYNPN_B": 1.0}
    zones = [a for a in aggs if a.id.startswith("reserve_zone.")]
    assert zones and all(a.rule == "equal" for a in zones)


def test_the_clock_replaces_the_timeline_function(m):
    from chatlmp_markets import clock_on

    c = clock_on(m, table(), DAY)
    assert c["da"]["interval_min"] == 60 and c["rt"]["interval_min"] == 5
    assert c["da"]["deadlines"]["offer_close"] == "09:30" and m.time_base == "UTC"
    assert not hasattr(M, "timeline")


def test_real_time_honours_day_ahead_commitments(m):
    rt = {p.id: p for p in m.rt_chain}
    assert rt["id_ruc"].carry_da == ("da_market", "da_ruc")


def test_ilc_is_a_capacity_row(m):
    rows = {g.id: g for g in m.injection_rows}
    assert set(rows) == {"ilc.swpp", "ilc.swpw"} and all(g.kind == "capacity" and g.floor.startswith("series:ilc.")
                                                         for g in rows.values())
