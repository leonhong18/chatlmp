"""The five invariants of the data model (docs/interfaces.md "Data model"), one test group each. They are the contract
every market package's MARKET and parameter table must meet; a market that breaks one cannot be built (or loaded)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.model import (Citation, Component, Dual, LocationSet, ModelError, Param, Pass, PriceOutput,
                                   Product, Requirement, Run, schema)
from chatlmp_markets.params import ParamError, ParamTable
from samples import caiso_like, nyiso_like, spp_like

CITE = Citation("Manual 11", "rev 130, 2026-06-01", "§2.7.1", "https://example.org/m11.pdf")


def P(key, value, frm, to=None, cite=CITE, **kw):
    return Param("toy", key, value, frm, to, cite, "high", **kw)


# ---- 1. Parameters: every Param has a Citation; ranges for one key never overlap ---------------------------------
class TestInvariant1Parameters:
    def test_a_param_without_a_citation_is_refused(self):
        with pytest.raises(ModelError, match="no Citation"):
            P("caps.offer", 1000, date(2020, 1, 1), cite=None)
        with pytest.raises(ModelError, match="Citation"):
            P("caps.offer", 1000, date(2020, 1, 1), cite=("Manual 11", "v1", "§1"))

    @pytest.mark.parametrize("field", ["doc", "version", "section"])
    def test_a_citation_names_doc_version_and_section(self, field):
        kw = {"doc": "OA Sch.1", "version": "2026-11-07", "section": "§5.6.2"}
        kw[field] = " "
        with pytest.raises(ModelError):
            Citation(**kw)

    def test_overlapping_ranges_are_refused(self):
        rows = [P("k", 1, date(2020, 1, 1), date(2020, 12, 31)), P("k", 2, date(2020, 6, 1))]
        with pytest.raises(ParamError, match="overlaps"):
            ParamTable("toy", rows)

    def test_an_open_ended_row_followed_by_another_is_an_overlap(self):
        rows = [P("k", 1, date(2020, 1, 1)), P("k", 2, date(2021, 1, 1))]
        with pytest.raises(ParamError, match="open-ended.*2020-12-31"):
            ParamTable("toy", rows)

    def test_two_rows_for_one_key_and_day_are_refused(self):
        rows = [P("k", 1, date(2020, 1, 1), date(2020, 1, 5)), P("k", 2, date(2020, 1, 1), date(2020, 1, 9))]
        with pytest.raises(ParamError, match="second row"):
            ParamTable("toy", rows)

    def test_contiguous_and_handoff_boundaries_are_not_overlaps(self):
        t = ParamTable("toy", [P("a", 130, date(2023, 5, 19), date(2026, 1, 8)), P("a", 120, date(2026, 1, 9)),
                               P("b", 1, date(2020, 1, 1), date(2020, 6, 1)), P("b", 2, date(2020, 6, 1))])
        assert t.value("a", date(2026, 1, 8)) == 130 and t.value("a", date(2026, 1, 9)) == 120
        assert t.value("b", date(2020, 5, 31)) == 1 and t.value("b", date(2020, 6, 1)) == 2  # the later row wins

    def test_every_error_is_reported_not_just_the_first(self):
        rows = [P("a", 1, date(2020, 1, 1)), P("a", 2, date(2021, 1, 1)),
                P("b", 1, date(2020, 1, 1)), P("b", 2, date(2020, 1, 1))]
        with pytest.raises(ParamError) as e:
            ParamTable("toy", rows)
        assert {i.key for i in e.value.issues} == {"a", "b"}


# ---- 2. Components: components sum to the LMP under each source's signs ------------------------------------------
class TestInvariant2Components:
    def test_nyiso_sign_adapter(self):
        m = nyiso_like()
        s = schema(m.components, "da_lbmp", "LBMP ($/MWHr)")
        # LBMP = energy + loss - posted congestion (the posted congestion is -γC)
        row = {"LBMP ($/MWHr)": 41.17, "energy": 38.50, "Marginal Cost Losses ($/MWHr)": 1.42,
               "Marginal Cost Congestion ($/MWHr)": -1.25}
        assert s.check([row]).ok
        wrong = schema([replace(m.components[2], sign={"da_lbmp": 1}), *m.components[:2]], "da_lbmp",
                       "LBMP ($/MWHr)")
        assert not wrong.check([row]).ok

    def test_four_components(self):
        s = schema(caiso_like().components, "rt", "LMP")
        assert s.check([{"LMP": 52.31, "MCE": 45.00, "MCL": 1.10, "MCC": -7.39, "MGHG": 13.60}]).ok
        r = s.check([{"LMP": 52.31, "MCE": 45.00, "MCL": 1.10, "MCC": -7.39, "MGHG": 13.70}])
        assert r.failures == 1 and r.worst[0][0] == 0 and r.worst[0][1] == pytest.approx(-0.10)

    def test_a_component_needs_a_sign_for_every_source_it_names(self):
        with pytest.raises(ModelError, match="differ"):
            Component("loss", {"da": "MLC", "rt": "MLC"}, {"da": 1})
        with pytest.raises(ModelError, match="1 or -1"):
            Component("loss", {"da": "MLC"}, {"da": 2})

    def test_two_components_cannot_read_one_column(self):
        m = spp_like()
        dup = Component("ghg", {"da_lmp": "MLC"}, {"da_lmp": 1})
        with pytest.raises(ModelError, match="both components"):
            replace(m, components=(*m.components, dup))


# ---- 3. Reserve sets ---------------------------------------------------------------------------------------------
class TestInvariant3ReserveSets:
    def test_every_product_sits_in_a_requirement(self):
        m = nyiso_like()
        with pytest.raises(ModelError, match="op30.*no requirement set"):
            replace(m, requirements=m.requirements[:2])

    def test_requirement_products_are_defined(self):
        m = nyiso_like()
        bad = Requirement("r", {"spin10", "reg"}, "NYCA", "min", "q", None)
        with pytest.raises(ModelError, match="'reg'"):
            replace(m, requirements=(*m.requirements, bad))

    def test_requirement_location_set_is_in_the_hierarchy(self):
        m = nyiso_like()
        bad = Requirement("r", {"spin10"}, "WEST", "min", "q", None)
        with pytest.raises(ModelError, match="not in the location hierarchy"):
            replace(m, requirements=(*m.requirements, bad))

    def test_hierarchies_nest_or_add_but_never_cycle(self):
        m = nyiso_like()
        cyc = (LocationSet("EAST", within=("NYC",)), *m.location_sets[1:])
        with pytest.raises(ModelError, match="cycle"):
            replace(m, location_sets=cyc)
        with pytest.raises(ModelError, match="itself"):
            LocationSet("X", within=("X",))
        assert spp_like().location_sets[0].relation == "add"

    def test_a_parent_must_exist(self):
        m = nyiso_like()
        with pytest.raises(ModelError, match="neither a location set nor an area"):
            replace(m, location_sets=(*m.location_sets, LocationSet("Z", within=("NOWHERE",))))


# ---- 4. Runs: a pricing run names its dispatch run; one price-setting pass per process ----------------------------
class TestInvariant4Runs:
    def test_a_pricing_run_names_its_dispatch_run(self):
        with pytest.raises(ModelError, match="must name its dispatch run"):
            Run("p", "pricing", (), "pen", "relaxed", None, {"energy"})
        m = nyiso_like()
        runs = (m.runs[0], replace(m.runs[1], from_run="nope"))
        with pytest.raises(ModelError, match="'nope'"):
            replace(m, runs=runs)

    def test_the_named_run_is_a_dispatch_run(self):
        m = nyiso_like()
        adder = Run("adder", "adder", (), "pen", "fixed", "dispatch", {"energy"})
        runs = (m.runs[0], adder, replace(m.runs[1], from_run="adder"))
        with pytest.raises(ModelError, match="a adder run"):
            replace(m, runs=runs)

    def test_exactly_one_pass_per_process_sets_prices(self):
        m = nyiso_like()
        two = (*m.da_passes[:3], replace(m.da_passes[3]), replace(m.da_passes[0], id="p6", sets_prices=True))
        with pytest.raises(ModelError, match="'da' has 2 price-setting passes"):
            replace(m, da_passes=two)
        none = tuple(replace(p, sets_prices=False) for p in m.rt_chain)
        with pytest.raises(ModelError, match="'rt' has 0"):
            replace(m, rt_chain=none)

    def test_processes_group_a_chain(self):
        m = caiso_like()  # HASP, FMM and RTD each settle: three processes, one setter each
        assert {k: [p.id for p in v] for k, v in m.processes().items()} == \
               {"hasp": ["hasp"], "fmm": ["stuc", "fmm"], "rtd": ["rtd"]}
        assert m.price_setter("fmm").id == "fmm"
        assert nyiso_like().price_setter("da").id == "p5"

    def test_pass_references(self):
        m = nyiso_like()
        with pytest.raises(ModelError, match="runs 'ghost'"):
            replace(m, da_passes=(*m.da_passes[:3], replace(m.da_passes[3], runs=("ghost",))))
        with pytest.raises(ModelError, match="carries commitments from 'rtc'"):
            replace(m, da_passes=(*m.da_passes[:3], replace(m.da_passes[3], carry_from="rtc")))
        with pytest.raises(ModelError, match="needs carry_from"):
            Pass("x", "bids", "carry", None, ("d",), None, True)


# ---- 5. Prices: every price output carries stamp, params_as_of and penalty_priced ---------------------------------
class TestInvariant5Prices:
    END = datetime(2026, 11, 7, 18, tzinfo=timezone.utc)

    def out(self, **kw):
        base = dict(market="nyiso_like", run="pricing", interval_end=self.END, stamp="9f1c2e", params_as_of=date(2026, 11, 7),
                    prices={"N1": {"energy": 38.5, "loss": 1.42, "congestion": -1.25, "lmp": 41.17}},
                    duals=(Dual("CENTRAL_EAST", "constraint", 12.0, False), Dual("r10t_east", "requirement", 775.0, True)))
        base.update(kw)
        return PriceOutput(**base)

    def test_a_complete_output(self):
        o = self.out()
        assert o.penalty_priced == {("constraint", "CENTRAL_EAST"): False, ("requirement", "r10t_east"): True}

    def test_stamp_is_required(self):
        with pytest.raises(ModelError, match="stamp"):
            self.out(stamp="")

    def test_params_as_of_is_a_day(self):
        with pytest.raises(ModelError, match="params_as_of"):
            self.out(params_as_of=None)
        with pytest.raises(ModelError, match="params_as_of"):
            self.out(params_as_of=datetime(2026, 11, 7))

    def test_penalty_priced_is_a_bool_on_every_dual(self):
        with pytest.raises(ModelError, match="penalty_priced"):
            Dual("c", "constraint", 1.0, None)
        with pytest.raises(ModelError, match="penalty_priced"):
            Dual("r", "requirement", 1.0, 1)

    def test_interval_end_is_canonical_utc(self):
        with pytest.raises(ModelError, match="UTC"):
            self.out(interval_end=datetime(2026, 11, 7, 18))

    def test_outputs_are_immutable(self):
        o = self.out()
        with pytest.raises(TypeError):
            o.prices["N1"]["lmp"] = 0.0  # type: ignore[index]
        with pytest.raises(AttributeError):
            o.stamp = "x"  # type: ignore[misc]


def test_samples_build():
    for f in (nyiso_like, spp_like, caiso_like):
        assert f().id
    assert Product("p", "down", 0, True, False).direction == "down"
