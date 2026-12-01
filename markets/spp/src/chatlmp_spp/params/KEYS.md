# SPP parameter keys

Every key in `params/*.csv`, what it means, its unit and the shared-engine feature(s) that will read it. Feature numbers (F1-F22) are the shared market layer's feature list (`chatlmp-markets`). `tests/test_params.py` fails if a key appears in a CSV and not here, or the other way round.

Conventions: `effective_from` is the earliest date the value is known to apply, and is never backdated past the evidence; `effective_to` is the last day (inclusive) and empty for current values. `list` values are semicolon-separated. Units `cpt_time` and `bool` are text; `bool` is `true` or `false`.

## Features referenced

- **F1**: price-component schema and decomposition
- **F2**: marginal losses
- **F3**: areas and links
- **F4**: reserve framework
- **F5**: run framework
- **F6**: soft constraints and penalty tables
- **F7**: fast-start pricing transforms
- **F8**: multi-pass DA orchestration
- **F9**: multi-interval look-ahead
- **F10**: aggregate and interface pricing
- **F11**: external areas
- **F12**: masked, unlocated supply back-cast
- **F14**: network-at-the-point inference
- **F15**: mitigation interface
- **F16**: timeline and settlement
- **F17**: coordination with neighbouring markets (CTS, market-to-market)
- **F18**: versioned rule parameters
- **F19**: data sources and their terms
- **F20**: pricing-node matching
- **F21**: offer-curve semantics
- **F22**: aggregate-injection rows

## aggregates.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `agg.hub.swpw_hub.exists` | A West trading hub exists | bool | F10 |
| `agg.hub.wapa_crsp_weight_rule` | The WAPA-CRSP FSE Resource Hub is weighted by cleared or dispatched MW, unlike the fixed hubs | text | F10 |
| `agg.hub.weight_rule` | Trading hub LMP and each component = fixed, pre-determined weights over member pnodes; the weights are read from the user's own `Hub_Definitions.csv` | text | F10 |
| `agg.interface.weight_rule` | Interface LMP and components = fixed weights over external pnodes | text | F10 |
| `agg.load_distribution.da_reference_day` | Reference day whose State Estimator load pattern weights DA bids and RUC load (OD-7: same weekday a week earlier, by default); used as the lag of each area's DA reference weights | text | F2, F10 |
| `agg.load_distribution.rt_reference` | State Estimator load pattern the RTBM distributes load by (SE-latest: the latest solution); used as the lag of each area's RT reference weights | text | F2, F10 |
| `agg.load_apnode.weight_rule` | Load APNode LMP is weighted by the market load distribution | text | F10 |
| `agg.settlement_location.types` | Settlement location types | list | F20 |

## areas.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `area.count` | Number of balancing authority areas in the market | count | F3 |
| `area.energy_component_count` | Number of energy components (MEC) per interval | count | F1, F3 |
| `area.energy_name` | Name the market gives the system energy price | text | F1 |
| `area.ids` | Balancing authority area ids as used in the market (BA code) | list | F3 |
| `area.interconnections` | Interconnection of each balancing area (`area:east` or `area:west`) | list | F3 |
| `area.solve_mode` | Default solve: one joint SCED over both BAAs; if infeasible, per-BAA with DC ties echoed | text | F3, F5 |
| `dc_tie.east_west_transfer_limit_mw` | Maximum East-West transfer with the ties in market | mw | F3 |
| `dc_tie.in_market` | West DC Ties that SCED dispatches | list | F3 |
| `dc_tie.loss_curve` | Directional piecewise loss curve of a West DC Tie | text | F3 |
| `dc_tie.miles_city.eligible_imeu_equipment` | The Miles City tie has a tariff addendum listing eligible incremental market efficiency use equipment | list | F3 |
| `dc_tie.miles_city.nominal_mw` | Nominal rating of the Miles City West DC Tie | mw | F3 |
| `dc_tie.parameters` | Per-tie parameters SPP holds for each West DC Tie | text | F3 |
| `dc_tie.sidney.eligible_imeu_equipment` | The Sidney (Virginia Smith) tie has a tariff addendum listing eligible incremental market efficiency use equipment | list | F3 |
| `dc_tie.sidney.nominal_mw` | Nominal rating of the Sidney (Virginia Smith) West DC Tie | mw | F3 |
| `dc_tie.stegall.eligible_imeu_equipment` | The Stegall tie has a tariff addendum listing eligible incremental market efficiency use equipment | list | F3 |
| `dc_tie.stegall.nominal_mw` | Nominal rating of the Stegall West DC Tie | mw | F3 |

## caps.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `caps.contingency_floor` | Contingency Reserve Offer Floor (negative) | usd_per_mw | F21 |
| `caps.contingency_offer` | Contingency Reserve (Spinning and Supplemental) Offer Cap | usd_per_mw | F21 |
| `caps.energy_offer.floor` | Energy Offer Floor (negative) | usd_per_mwh | F21 |
| `caps.energy_offer.safety_net` | Safety-Net Energy Offer Cap; offers above it need cost verification | usd_per_mwh | F21 |
| `caps.energy_offer.unverified_default` | Default cap applied to an energy offer above $1,000 until verified | usd_per_mwh | F21 |
| `caps.energy_offer.verified_adder_max` | Maximum cost-uncertainty adder on a cost-verified offer above the safety-net cap | usd_per_mwh | F21 |
| `caps.energy_offer.verified_clearing_max` | Cap on a cost-verified energy offer used in clearing (above it: make-whole only) | usd_per_mwh | F21 |
| `caps.interchange_offer` | Import/Export Transaction Offer Cap | usd_per_mwh | F21 |
| `caps.noload_floor` | No-Load Offer Floor | usd_per_hr | F21 |
| `caps.regdn_floor` | Regulation-Down Service Offer Floor (negative) | usd_per_mw | F21 |
| `caps.regdn_mileage_floor` | Regulation-Down Mileage Offer Floor | usd_per_mw | F21 |
| `caps.regdn_offer` | Regulation-Down Service Offer Cap | usd_per_mw | F21 |
| `caps.regup_floor` | Regulation-Up Service Offer Floor (negative) | usd_per_mw | F21 |
| `caps.regup_mileage_floor` | Regulation-Up Mileage Offer Floor | usd_per_mw | F21 |
| `caps.regup_offer` | Regulation-Up Service Offer Cap | usd_per_mw | F21 |
| `caps.startup_floor` | Start-Up Offer Floor | usd | F21 |
| `caps.uncertainty_floor` | Uncertainty Reserve Offer Floor | usd_per_mw | F21 |
| `caps.uncertainty_offer` | Uncertainty Reserve Offer Cap (offline UR offers) | usd_per_mw | F21 |
| `caps.verified_offer.cost_submission_days` | Days after the Operating Day within which actual-cost evidence must reach the MMU for make-whole above $2,000 | days | F21 |
| `caps.verified_offer.verification_deadline_days` | Calendar days after the Operating Day by which MMU verification of actual costs must finish (noon the business day before) | days | F21 |
| `caps.virtual_offer` | Virtual Energy Offer Cap | usd_per_mwh | F21 |

## clearing.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `clearing.da.ilc_in_scuc` | Instantaneous Load Capacity requirement enforced in DA and RUC | bool | F22 |
| `clearing.da.structure` | DA Market structure | text | F8 |
| `clearing.offer.max_pairs` | Maximum price/quantity pairs in an energy offer or bid curve | count | F21 |
| `clearing.offer.shape_flag` | Each curve is all "slope" (piecewise-linear) or all "block" (each MW priced at the upper point); a per-offer flag (Use_Bid_Slope in masked files) | text | F21 |
| `clearing.offer.startup_temperatures` | Start-up offers are given for these temperature states | list | F21 |
| `clearing.rt.structure` | RTBM structure | text | F9 |
| `clearing.ruc.da_start_cpt` | Day-Ahead RUC starts at this time or 45 minutes after DA results post, whichever is later | cpt_time | F8, F16 |
| `clearing.ruc.intraday_cadence_hours` | Intra-Day RUC cadence (at least every this many hours) | hours | F8 |
| `clearing.runs` | SCED produces a dispatch solution (MW, DLMP) and a pricing solution (all settled prices) | list | F5 |

## data_terms.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `data.offer_disclosure_lag_days` | Days after the operating day before offers and bids are released | days | F12, F19 |
| `data.offer_disclosure_masked` | Released offers carry a masked RCode, with no Settlement Location, no identity and no BAA | bool | F12, F19 |
| `data.terms.automated_access` | Automated access to SPP public data | text | F19 |
| `data.terms.commercial_use` | Commercial use of portal information | text | F19 |
| `data.terms.redistribution` | Redistribution of portal material | text | F19 |

## demand_curves.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `curve.contingency.base_price` | Contingency Reserve scarcity price at factor 1.0 = safety-net energy cap + contingency offer cap | usd_per_mw | F4, F6 |
| `curve.contingency.breakpoints_share` | Contingency shortage breakpoints as a share of the SPP RSG requirement above BAACRM | list | F4 |
| `curve.contingency.factors` | Contingency Reserve scarcity factors by shortage step | list | F4 |
| `curve.energy_includes_shortage_price` | LMP includes the demand-curve price when an incremental MW of energy worsens a shortage | bool | F1, F4 |
| `curve.energy_shortage_requirement_rule` | Under an energy shortage the energy requirement is reduced to available capacity; LMPs carry reserve and RegUp curve prices | text | F4, F6 |
| `curve.levels_add` | BAA-level and Reserve Zone-level curves add; each applies independently in the dispatch and pricing solutions, DA and RT | bool | F4, F5 |
| `curve.ramp.max_price_method` | Ramp maximum scarcity price: average cost per MW to recover cold start-up + min-run x no-load + energy at minimum for eligible fast-start units, previous 3 months | text | F4, F18 |
| `curve.ramp.min_price_dn` | Floor on Ramp Capability Down demand curve prices | usd_per_mw | F4 |
| `curve.ramp.min_price_up` | Floor on Ramp Capability Up demand curve prices | usd_per_mw | F4 |
| `curve.ramp.step_pct` | Ramp Capability shortage breakpoints as a percent of the requirement | list | F4 |
| `curve.ramp.step_share` | Ramp Capability step prices as fractions of the monthly maximum scarcity price | list | F4 |
| `curve.reg.base_price_method` | How the monthly Regulation Base Demand Price is built (posted per BAA on the portal) | text | F4, F18 |
| `curve.reg.breakpoints_pct` | Regulation shortage breakpoints as a percent of the BAA requirement | list | F4 |
| `curve.reg.capacity_scarcity_price_rule` | Under capacity scarcity the price is the greater of marginal clearing cost and factor x base price | text | F4 |
| `curve.reg.factors` | Regulation scarcity factors by shortage step (multiply the Regulation Base Demand Price) | list | F4 |
| `curve.reg.price_cap` | Regulation scarcity maximum = regulation offer cap + contingency offer cap | usd_per_mw | F4, F6 |
| `curve.uncertainty.min_price` | Floor on Uncertainty Reserve demand curve prices | usd_per_mw | F4 |
| `curve.uncertainty.step_factor` | Uncertainty Reserve step prices as multiples of the Regulation Base Demand Price | list | F4 |
| `curve.uncertainty.step_pct` | Uncertainty Reserve shortage breakpoints as a percent of the requirement | list | F4 |

## fast_start.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `fast_start.composite_example_da` | Worked example, DA: start-up $100, no-load $50, MaxEcon 10 MW, offer $15, MRT 26 min -> composite | usd_per_mwh | F7 |
| `fast_start.composite_example_rt` | Worked example, RTBM: same inputs, 5-minute intervals (6 intervals) -> composite | usd_per_mwh | F7 |
| `fast_start.composite_formula` | Composite energy offer: each breakpoint + start-up/(MaxEcon x MRT rounded up to whole intervals) + no-load/(MaxEcon x (n intervals/intervals per hour)) | text | F7 |
| `fast_start.eligible.min_run_max_min` | Fast-Start Resource: minimum run time at or below this | minutes | F7 |
| `fast_start.eligible.startup_max_min` | Fast-Start Resource: start-up time at or below this | minutes | F7 |
| `fast_start.load_shed_offset_enabled` | Load-shed and emergency-import offset applied in the RTBM pricing solution only (RR628; AE §6.2.5) | bool | F5, F7 |
| `fast_start.minimum_limit_in_pricing` | Minimum operating limit of an SPP-committed FSR in the pricing solution | mw | F7 |
| `fast_start.pricing_enabled` | Fast-start pricing (composite offers and minimum relaxed to zero) in the pricing solution | bool | F7 |
| `fast_start.scope` | Composite offer and minimum relaxation apply to SPP-committed FSRs only (not self-committed) | text | F7 |

## footprint.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `footprint.east.line_miles` | SPP East BA transmission line miles (SPP published yardstick) | miles | F20 |
| `footprint.east.substations` | SPP East BA substations (SPP published yardstick) | count | F20 |
| `footprint.west.line_miles` | SPP West BA transmission line miles (SPP published yardstick) | miles | F20 |
| `footprint.west.substations` | SPP West BA substations (SPP published yardstick) | count | F20 |

## interchange.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `interchange.m2m.da_settlement` | Whether there is a DA request-and-settle M2M exchange | bool | F17 |
| `interchange.m2m.partner` | Market-to-market partner and agreement | text | F17 |
| `interchange.parallel_flow_forecast_in_da` | DA Market model includes parallel-flow forecasts and RCF firm-flow-entitlement adjustments | bool | F11 |
| `interchange.settles_at` | Interchange settles at External Interface settlement locations (fixed-weight pnode averages) | text | F10, F11 |
| `interchange.transaction_types` | Import and export transaction types | list | F11 |

## losses.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `loss.in_lmp` | Whether the LMP contains a marginal loss component (it does; only ERCOT is lossless) | bool | F1, F2 |
| `loss.lmp_formula` | LMP decomposition used for the E0 identity | text | F1 |
| `loss.load_forecast_net_of_losses` | Estimated losses are removed from load forecasts before clearing (RUC and RTBM) | bool | F2 |
| `loss.method` | Loss method: linearized marginal loss sensitivity factors around an operating point, against a distributed-load reference | text | F2 |
| `loss.mlc_formula` | Marginal loss component formula | text | F2 |
| `loss.reference_bus` | Reference bus definition for MEC, MLC and MCC | text | F2, F3 |
| `loss.surplus_refund` | Over-collected loss revenue is refunded to Asset Owners with net withdrawals in proportion to the loss revenue each paid | text | F2, F16 |

## mitigation.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `mitigation.applied_in` | Mitigation is applied in the SCED pricing solution | text | F5, F15 |
| `mitigation.conduct_threshold_fca_pct` | Offer increase over the Mitigated Energy Offer that triggers the conduct test inside a Frequently Constrained Area | pct | F15 |
| `mitigation.conduct_threshold_other_pct` | Same trigger outside an FCA | pct | F15 |
| `mitigation.fca_list` | Designated Frequently Constrained Areas | list | F15 |
| `mitigation.fca_min_binding_hours` | Expected binding hours in a 12-month period for a Frequently Constrained Area (with a pivotal supplier) | hours | F15 |
| `mitigation.framework` | Mitigation framework | text | F15 |
| `mitigation.impact_threshold_lmp` | Market impact test: LMP rise from not mitigating, per BAA | usd_per_mwh | F15 |
| `mitigation.impact_threshold_mcp` | Market impact test: MCP rise (excluding ramp MCPs), per BAA | usd_per_mwh | F15 |
| `mitigation.impact_threshold_mwp` | Market impact test: make-whole payment rise (a per-MWh threshold in the Protocols text) | usd_per_mwh | F15 |
| `mitigation.lri_offer_cap_pct` | Cap above the Mitigated Energy Offer for a resource committed for a Local Reliability Issue | pct | F15 |
| `mitigation.min_offer_price_tested` | Energy offers below this price are not tested for economic withholding | usd_per_mwh | F15 |
| `mitigation.offer_parameter_thresholds` | Offer parameter screens (time-based +3 h or +6 h total; minimum-type +100%; maximum-type -50%; LRI minimum economic +25%) | text | F15 |
| `mitigation.rldf_threshold_pct` | Resource-to-Load Distribution factor at or below which a resource has local market power on a binding constraint | pct | F15 |
| `mitigation.virtual_divergence_threshold_pct` | Four-week average DA-RT LMP divergence (LMP_RT/LMP_DA - 1) beyond +/- this value is excessive | pct | F15 |
| `mitigation.virtual_restriction_months` | Months a participant is barred from a location after causing excessive divergence | months | F15 |

## observed.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `obs.da_constraint_breach_share` | Share of day-ahead hours with a relaxed operating constraint (the MMU's published figure) | pct | F6 |
| `obs.mitigation_frequency_max` | Highest mitigation frequency across categories (the MMU's published bound) | pct | F15 |
| `obs.rt_constraint_breach_share` | Share of real-time intervals with a relaxed (VRL-priced) operating constraint | pct | F6 |

## penalties.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `penalty.relaxation_rule` | When a constraint cannot be met at or below its VRL, its limit is raised to the solved flow and the shadow price ends at about the VRL | text | F6 |
| `penalty.vrl.applies_in_runs` | VRLs apply independently in the dispatch and pricing solutions, DA and RT | list | F5, F6 |
| `penalty.vrl.global_power_balance` | VRL for the global power balance constraint, per BAA | usd_per_mw | F6 |
| `penalty.vrl.operating.band_100_101` | VRL (cap on shadow price) for a non-M2M operating constraint loaded in band 100-101 percent | usd_per_mw | F6 |
| `penalty.vrl.operating.band_101_102` | VRL (cap on shadow price) for a non-M2M operating constraint loaded in band 101-102 percent | usd_per_mw | F6 |
| `penalty.vrl.operating.band_102_103` | VRL (cap on shadow price) for a non-M2M operating constraint loaded in band 102-103 percent | usd_per_mw | F6 |
| `penalty.vrl.operating.band_103_104` | VRL (cap on shadow price) for a non-M2M operating constraint loaded in band 103-104 percent | usd_per_mw | F6 |
| `penalty.vrl.operating.band_edges_pct` | Loading bands (percent of limit) at which the operating-constraint VRL steps | list | F6 |
| `penalty.vrl.operating.band_over_104` | VRL (cap on shadow price) for a non-M2M operating constraint loaded in band over-104 percent | usd_per_mw | F6 |
| `penalty.vrl.operating.m2m` | VRL for an operating constraint under market-to-market coordination | text | F6, F17 |
| `penalty.vrl.regup_spin` | VRL for the Regulation-Up plus Spinning Reserve constraint, per Reserve Zone | usd_per_mw | F4, F6 |
| `penalty.vrl.resource_capacity` | VRL for resource capacity constraints | usd_per_mw | F6 |
| `penalty.vrl.resource_ramp` | VRL for resource ramp constraints | usd_per_mw | F6 |
| `penalty.vrl.review_cycle` | VRLs are analysed each year, approved by the SPP Board, and need FERC acceptance before use | text | F18 |

## reserves.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `reserve.cleared_on_lost_opportunity_cost` | Products cleared on lost opportunity cost only, with no offers (online UR also) | list | F4 |
| `reserve.constraint_families` | Number of nested reserve constraint families, each at BAA and Reserve Zone level | count | F4 |
| `reserve.contingency.products` | Products that make up Contingency Reserve | list | F4 |
| `reserve.contingency.sharing_group_east` | Reserve sharing group method that sizes East Contingency Reserve | text | F4 |
| `reserve.contingency.sharing_group_west` | Reserve sharing group method that sizes West Contingency Reserve | text | F4 |
| `reserve.ilc.in_dam_share_max` | Maximum share of the calculated Instantaneous Load Capacity requirement that SPP may include in the DA Market | pct | F22 |
| `reserve.ilc.priced` | Whether Instantaneous Load Capacity has its own price | bool | F22 |
| `reserve.mileage_products` | Products with mileage offers and RTBM mileage MCPs | list | F4 |
| `reserve.offline_eligible` | Products offline resources may provide (all others are online only) | list | F4 |
| `reserve.price_cascading` | MCP(RegUp) >= MCP(Spin) >= MCP(Supp), per BAA and per Reserve Zone; each product price is the sum of the duals of every requirement it counts toward | bool | F4 |
| `reserve.products` | Reserve products the market clears (semicolon list: regup, regdn, spin, supp, ramp_up, ramp_dn, uncertainty) | list | F4 |
| `reserve.ramp_sharing.default_energy_regdn` | Default ramp sharing between Energy and Regulation-Down | pct | F4 |
| `reserve.ramp_sharing.default_energy_regup` | Default ramp sharing between Energy and Regulation-Up | pct | F4 |
| `reserve.ramp_sharing.default_energy_regup_spin` | Default ramp sharing across Energy, Regulation-Up and Spinning Reserve | pct | F4 |
| `reserve.ramp_sharing.default_spin_ramp` | Default ramp sharing between Spinning Reserve and ramping capability | pct | F4 |
| `reserve.ramp_sharing.published.regdn` | Ramp sharing setting for Regulation-Down the portal page states (operational, changes without notice) | pct | F4 |
| `reserve.ramp_sharing.published.regup` | Ramp sharing setting for Regulation-Up the portal page states (operational, changes without notice) | pct | F4 |
| `reserve.ramp_sharing.published.spin` | Ramp sharing setting for Spinning Reserve the portal page states (operational, changes without notice) | pct | F4 |
| `reserve.ramp_sharing.published.supp` | Ramp sharing setting for Supplemental Reserve the portal page states (operational, changes without notice) | pct | F4 |
| `reserve.requirement.post_deadline_cpt` | Latest time (CPT, day ahead) at which BAA requirements and Reserve Zone min/max are posted | cpt_time | F4, F16 |
| `reserve.response_min.ramp` | Ramp Capability Up/Down response time | minutes | F4 |
| `reserve.response_min.spin` | Spinning Reserve response time | minutes | F4 |
| `reserve.response_min.supp` | Supplemental Reserve response time (online or offline) | minutes | F4 |
| `reserve.response_min.uncertainty` | Uncertainty Reserve response time (also its horizon) | minutes | F4 |
| `reserve.substitution.ramp_and_uncertainty` | Ramp Capability and Uncertainty Reserve are not eligible for substitution | bool | F4 |
| `reserve.substitution.regup_for_contingency` | Regulation-Up offers may meet the Contingency Reserve requirement | bool | F4 |
| `reserve.substitution.spin_for_supp` | Spinning Reserve offers may meet the Supplemental Reserve requirement | bool | F4 |
| `reserve.zone.config_effective_dates` | Month-day pairs on which a new Reserve Zone configuration takes effect (semi-annual study) | list | F4, F20 |
| `reserve.zone.minmax_study_frequency` | How often Reserve Zone minimum and maximum Operating Reserve are recomputed | text | F4 |

## settlement.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `settlement.da_interval_min` | DA settlement interval | minutes | F16 |
| `settlement.price_corrections` | Price corrections follow IMP 7.2 (RePrice files on the portal) | text | F16 |
| `settlement.rt_energy_divisor` | MW to MWh divisor for a 5-minute RT interval | ratio | F16 |
| `settlement.rt_interval_min` | RTBM settlement interval for energy, reserves and interchange | minutes | F16 |
| `settlement.rtbm_failure_fallback_intervals` | When the RTBM fails, MCPs fall back to the last values for up to this many intervals, then to DA MCPs | count | F16 |
| `settlement.two_settlement` | RT energy settles on RT LMP x (meter - DA cleared - bilateral schedules); load symmetric | bool | F16 |

## timeline.csv

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `timeline.da.dispatch_results_cpt` | DA dispatch-solution results posted by; LMPs and MCPs follow | cpt_time | F16 |
| `timeline.da.offer_close_cpt` | DA Market offer and bid close (latest) | cpt_time | F16 |
| `timeline.integrated_marketplace_live` | The Integrated Marketplace is live | bool | F16, F18 |
| `timeline.markets_plus_go_live` | Markets+ (separate western market, own tariff) planned go-live month | month | F18 |
| `timeline.order841_storage_live` | Market Storage Resources (Order 841 compliance) live | bool | F18 |
| `timeline.ramp_product_live` | Ramp Capability Up/Down products live | bool | F4, F18 |
| `timeline.rto_west_live` | SPP West (SWPW) is in the Integrated Marketplace | bool | F3, F18 |
| `timeline.uncertainty_reserve_live` | Uncertainty Reserve live | bool | F4, F18 |
| `timeline.ur_requirement_change` | Uncertainty Reserve requirement changed to back out only the Ramp Capability Up requirement | bool | F4, F18 |
| `timeline.weis_live` | Western Energy Imbalance Service (separate market, not the Integrated Marketplace) operating | bool | F18 |

## Referenced keys (not in these tables)

The `Market` names `registry:` and `series:` references (interface v2 grammar, `chatlmp_markets.model.refs`) in the fields the shared engine resolves at the interval being cleared. They are not parameters. Each family is declared in `src/chatlmp_spp/references.py` (`DECLARED`: the pattern, where it comes from, whether anything supplies it yet); a test keeps the market and the declaration equal.

## Gaps the definition works around

- **Onset of rules read only in the current documents.** Keys the definition reads start at the document read (the Protocols revision of 2026-11-03; `open: onset`), so `market.build(day)` refuses any earlier day, the start of the two-area market (2026-04-01) included. Backfilling those onsets from earlier Protocol revisions is the next table task; `tests/test_market.py` pins the earliest day that builds.
- **Regulation response time.** No `reserve.response_min.reg` row: the Protocols say regulation is deployed by AGC and give no minutes, so regulation has `response_min=None` (no response window).
- **West DC Ties.** No directional limits, ramp rates or loss curves are public (`dc_tie.loss_curve`, `dc_tie.parameters`): each link has one limit for both directions and no loss curve or ramp. Ties enter the market from `dc_tie.in_market`; Sidney is out of it. No operational outage posting is kept: a tie's limit is its nominal rating, and whether it flowed is what the user's DC-tie files say.
- **Instantaneous Load Capacity.** Neither the requirement nor its distribution is published: `rules.ilc.ilc_rows` is one `InjectionRow(kind="capacity")` per area whose `floor` is a `series:` reference nothing supplies yet.
- **DC tie turn-around.** No turn-around row exists (`dc_tie.parameters`: not public), so links carry no `turnaround`; add the row, then `Link.turnaround`.
- **Hubs and Reserve Zones.** Their ids and members come from SPP's own files, so no table lists them: the `Market` defines
  no hub location and no Reserve Zone set, and the back-cast takes the hubs and their weights from your
  `Hub_Definitions.csv` (`SppData.aggregates`) and the zones from your files. Requirements are per balancing area.
- **File formats.** Column names, decimals, the files' BAA codes and the time-base column are the published file format,
  held as constants in the readers (`files.py`, `data/_read.py`), and each file you supply is checked against them when
  read; they are not parameters.
