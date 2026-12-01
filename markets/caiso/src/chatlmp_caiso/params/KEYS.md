# Parameter keys

Every key in `params/*.csv`, with its meaning, unit and the shared-engine features (F1 to F22, listed below) that will consume it. This file is checked against the CSVs by `tests/test_params.py`: a key in a CSV without a line here fails the test, and so does a line here without a key.

## Conventions

- One row per `(key, effective_from)`. ISO dates. `effective_to` is empty for a value still in force. Ranges of one key never overlap.
- **`effective_from` is the earliest date the value was verified in force**, not necessarily the date it began. A row citing a tariff version "as of 2026-05-01" starts on 2026-05-01 unless its note says otherwise. A row whose `effective_from` equals its cited document's version date (the date in `version`: "as of", "revised", "last updated", a release date) is therefore known true only as of that date, and its note must say so ("Known true as of <date>" or "Earliest verified date"); `tests/test_params.py` fails a row that does not. Dates of Chat LMP's own policies and of readings of public pages are exempt, and the test lists no row-level exceptions. Where a start earlier than the cited version is only inferred, the note says it is inferred. Values from before 2026-05-01 were not collected (see `docs/sources.md`, open item H1). A lookup before the first row of a key must fail, never fall back.
- Units: `$/MWh` for prices unless the unit column says otherwise; `%` is percent (20 means 20 percent); `fraction` is 0 to 1; `bool` is 0 or 1; `list` is semicolon-separated; `text` is a rule name or sentence for a human or a rule module; `date` and `year` hold their value as text.
- `confidence`: `high` = read in a primary source in force; `medium` = primary source read but with a stated gap (redline text, an assumed day, a layout seen only in a file, a rule corroborated only by secondary text); `low` = inferred, unconfirmed or open. Every non-high row has a note naming what is open.
- **No key holds a value taken from CAISO's files.** Every row cites a public rule document (tariff, business practice manual, OASIS Interface Specification, the Western Energy Markets pages, CAISO's terms) or is Chat LMP's own stated policy. The file-format facts the readers need (component names and signs, decimals and the identity tolerance, the `-APND` suffix, the HE25 label, error codes) are named constants in the adapters (`data/oasis.py`, `data/lmp.py`, `data/clock.py`), checked against your own files when they are read. Pricing-node, hub, LAP and registry ids come from your own files at run time.
- Penalty keys read `penalty.<market>.<constraint>.<run>[.<basis>]`: market is `ifm`, `ruc` or `rtm`; run is `scheduling` or `pricing`; basis is `cap1000` (soft-cap set) or `cap2000` (hard-cap set). RUC has one set only. Negative values penalise supply reduction.

## Shared-engine features

F1 price-component schema; F2 marginal losses; F3 areas and links; F4 reserve framework; F5 run framework (scheduling and pricing runs, regime switch); F6 soft constraints and penalty tables; F7 fast-start pricing; F8 multi-pass day-ahead orchestration; F9 multi-interval look-ahead; F10 aggregate and interface pricing; F11 external areas; F12 masked, unlocated supply back-cast; F13 fundamental supply stack; F14 network-at-the-point inference; F15 mitigation interface; F16 timeline and settlement; F17 coordination with neighbouring markets; F18 versioned rule parameters; F19 data access, file reading and terms; F20 pricing-node matching; F21 offer-curve semantics; F22 aggregate-injection rows.

## `caps.csv`

Offer caps and floors (what a bid may say). 14 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `bid.energy.soft_cap` | Soft energy bid cap: maximum energy bid the market clears without cost verification. Also scales the pricing-run penalty set (penalties.csv, basis cap1000). | $/MWh | F21, F6, F5 |
| `bid.energy.hard_cap` | Hard energy bid cap: maximum cleared energy bid after cost verification. | $/MWh | F21, F6, F5 |
| `bid.energy.floor` | Minimum energy bid price. | $/MWh | F21 |
| `bid.as.cap` | Maximum ancillary service bid price. | $/MWh | F4, F21 |
| `bid.as.floor` | Minimum ancillary service bid price. | $/MW-h | F4, F21 |
| `bid.reg_mileage.cap` | Maximum regulation mileage bid price. | $/MW | F4, F21 |
| `bid.reg_mileage.floor` | Minimum regulation mileage bid price. | $/MW | F4, F21 |
| `bid.ruc_availability.cap` | Maximum RUC availability bid price. | $/MW-h | F4, F21 |
| `bid.ruc_availability.floor` | Minimum RUC availability bid price. | $/MW-h | F4, F21 |
| `bid.ir.cap` | Maximum imbalance-reserve availability bid. | $/MW-h | F4, F21 |
| `bid.min_load_cost.hard_cap` | Cap on minimum-load cost per MWh of minimum load. | $/MWh | F21 |
| `bid.min_load_cost.min_load_floor_mw` | Smallest minimum load (MW) used when applying the minimum-load hard cap. | MW | F21 |
| `bid.registered_cost.max_pct_of_proxy` | Cap on registered start-up and minimum-load cost as a percent of projected proxy cost. | % | F21 |
| `bid.transition_cost.max_pct` | Cap on registered multi-stage transition cost. | % | F21 |

## `demand_curves.csv`

Scarcity reserve demand curves, energy shortage price, imbalance-reserve and flexible-ramp curve parameters. 19 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `scarcity.cap_basis` | Which cap the scarcity percentages multiply. | text | F4, F5 |
| `scarcity.reg_up.pct_of_cap` | Regulation Up scarcity reserve demand curve value, percent of cap. | % | F4 |
| `scarcity.spin.pct_of_cap` | Spinning reserve scarcity value, percent of cap. | % | F4 |
| `scarcity.non_spin.tier1.pct_of_cap` | Non-spinning scarcity value, tier 1. | % | F4 |
| `scarcity.non_spin.tier2.pct_of_cap` | Non-spinning scarcity value, tier 2. | % | F4 |
| `scarcity.non_spin.tier3.pct_of_cap` | Non-spinning scarcity value, tier 3. | % | F4 |
| `scarcity.non_spin.tier1.max_mw` | Upper shortage limit of non-spinning tier 1. | MW | F4 |
| `scarcity.non_spin.tier2.max_mw` | Upper shortage limit of non-spinning tier 2. | MW | F4 |
| `scarcity.reg_down.tier1.pct_of_cap` | Regulation Down scarcity value, tier 1. | % | F4 |
| `scarcity.reg_down.tier2.pct_of_cap` | Regulation Down scarcity value, tier 2. | % | F4 |
| `scarcity.reg_down.tier3.pct_of_cap` | Regulation Down scarcity value, tier 3. | % | F4 |
| `scarcity.reg_down.tier1.max_mw` | Upper shortage limit of Regulation Down tier 1. | MW | F4 |
| `scarcity.reg_down.tier2.max_mw` | Upper shortage limit of Regulation Down tier 2. | MW | F4 |
| `scarcity.upward_sum.pct_of_cap` | Upward-sum scarcity value, percent of cap. | % | F4 |
| `energy_shortage.soft.pricing_parameter` | Energy shortage price under the soft regime. | text | F5, F6 |
| `energy_shortage.hard.pricing_parameter` | Energy shortage price under the hard regime. | text | F5, F6 |
| `ir.procurement_curve.upper_bound` | Upper bound of the imbalance-reserve procurement (demand) curve. | $/MWh | F4 |
| `frp.demand_curve.price_ceiling_up` | Flexible ramp up demand-curve price cap. | $/MWh | F4, F6 |
| `frp.demand_curve.price_floor_down` | Flexible ramp down demand-curve price floor. | $/MWh | F4, F6 |

## `reserves.csv`

Ancillary service, imbalance reserve (IR), reliability capacity (RC) and flexible ramp (FRP) requirement rules. 56 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `reserves.as.products` | Ancillary service products procured by CAISO. | list | F4 |
| `reserves.as.cascade.enabled` | Whether upward AS requirements cascade. | bool | F4 |
| `reserves.as.cascade.order` | Cascading hierarchy of upward AS. | list | F4 |
| `reserves.ir.in_as_cascade` | Whether imbalance reserves take part in AS cascading. | bool | F4 |
| `reserves.as.max_upward_capacity.enforced_per_region` | Maximum upward AS capacity constraint is enforced per AS region. | bool | F4, F22 |
| `reserves.regulation.enforced_region` | Region where regulation requirements are enforced. | text | F4 |
| `reserves.regulation.requirement_basis` | How the hourly regulation requirement is set. | text | F4 |
| `reserves.reg_mileage.lookback_days` | Look-back for the system mileage multiplier and average mileage. | days | F4 |
| `reserves.operating_reserve.pct_of_load` | Operating-reserve target: percent of hourly integrated load (plus the generation term below). | % | F4 |
| `reserves.operating_reserve.pct_of_generation` | Operating-reserve target: percent of hourly integrated generation. | % | F4 |
| `reserves.operating_reserve.solar_at_risk_pct` | Percent of at-risk solar forecast in the operating-reserve target. | % | F4 |
| `reserves.operating_reserve.includes_largest_contingency` | Single largest contingency is one of the operating-reserve target terms. | bool | F4 |
| `reserves.as.requirements_publication` | When AS requirements are published. | text | F16, F19 |
| `reserves.ir.products` | Imbalance reserve products. | list | F4 |
| `reserves.rc.products` | Reliability capacity products. | list | F4, F8 |
| `ir.requirement.percentile_up` | Percentile of net-load uncertainty for the upward imbalance reserve requirement. | percentile | F4, F13 |
| `ir.requirement.percentile_down` | Percentile for the downward imbalance reserve requirement. | percentile | F4, F13 |
| `ir.requirement.diversity_benefit_reduction` | IR requirement is reduced by the EDAM diversity benefit. | bool | F4 |
| `ir.requirement.regression_window_days` | Rolling days in the IR mosaic quantile regression. | days | F13, F4 |
| `ir.requirement.dynamic_threshold_percentile_up` | Dynamic threshold percentile bounding the IRU requirement. | percentile | F4 |
| `ir.requirement.dynamic_threshold_percentile_down` | Dynamic threshold percentile bounding the IRD requirement. | percentile | F4 |
| `ir.requirement.static_threshold_percentile_up` | Static threshold percentile for the IRU requirement. | percentile | F4 |
| `ir.requirement.static_threshold_percentile_down` | Static threshold percentile for the IRD requirement. | percentile | F4 |
| `ir.requirement.floor_mw` | Floor threshold for IRU and IRD requirements. | MW | F4 |
| `ir.deployment_factor` | Deployment factor for imbalance-reserve deliverability scenarios. | fraction | F4 |
| `ir.deployment.enforced_constraints` | Transmission constraint types enforced in IR deployment scenarios. | list | F4, F6 |
| `ir.envelope_multiplier.ifm` | Storage state-of-charge envelope multiplier for IR in the IFM. | fraction | F4 |
| `rc.envelope_multiplier.ruc` | Storage state-of-charge envelope multiplier for RCU in RUC. | fraction | F4 |
| `frp.products` | Flexible ramp products. | list | F4 |
| `frp.requirement.percentile_up` | Percentile of net-load uncertainty for the FRU requirement. | percentile | F4, F13 |
| `frp.requirement.percentile_down` | Percentile for the FRD requirement. | percentile | F4, F13 |
| `frp.requirement.regression_window_days` | Rolling days in the FRP mosaic quantile regression. | days | F13, F4 |
| `frp.requirement.dynamic_threshold_percentile_up` | Dynamic threshold percentile bounding the FRU requirement. | percentile | F4 |
| `frp.requirement.dynamic_threshold_percentile_down` | Dynamic threshold percentile bounding the FRD requirement. | percentile | F4 |
| `edam.rse.deminimis_mw` | De minimis RSE failure: absolute MW floor. | MW | F8 |
| `edam.rse.deminimis_pct_of_ir_requirement` | De minimis RSE failure: percent of upward IR requirement. | % | F8 |
| `edam.rse.tier3_pct_of_ir_requirement` | RSE failure tier 3 threshold. | % | F8 |
| `edam.rse.enforces_intra_baa_transmission` | Whether the RSE enforces intra-BAA transmission constraints. | bool | F8, F3 |
| `product.reg_up.response_min` | Response window of reg_up. | minutes | F4 |
| `product.reg_down.response_min` | Response window of reg_down. | minutes | F4 |
| `product.spin.response_min` | Response window of spin. | minutes | F4 |
| `product.non_spin.response_min` | Response window of non_spin. | minutes | F4 |
| `product.iru.response_min` | Response window of iru. Ambiguous: the 30 is the tariff's 30-minute ramp limit on an IR bid (31.3.1.5.4); the tariff also requires 15-minute dispatchability (31.3.1.5.2) and defines no response time. See the row's note. | minutes | F4 |
| `product.ird.response_min` | Response window of ird. Ambiguous: the 30 is the tariff's 30-minute ramp limit on an IR bid (31.3.1.5.4); the tariff also requires 15-minute dispatchability (31.3.1.5.2) and defines no response time. See the row's note. | minutes | F4 |
| `product.fru.response_min` | Response window of fru. | minutes | F4 |
| `product.frd.response_min` | Response window of frd. | minutes | F4 |
| `product.spin.duration_min` | Minimum sustained duration of spin (day-ahead value). | minutes | F4 |
| `product.non_spin.duration_min` | Minimum sustained duration of non_spin (day-ahead value). | minutes | F4 |
| `product.reg_up.duration_min` | Minimum sustained duration of reg_up (day-ahead value). | minutes | F4 |
| `product.reg_up.duration_rt_min` | Real-time continuous-energy duration of reg_up. | minutes | F4 |
| `product.reg_down.duration_min` | Minimum sustained duration of reg_down (day-ahead value). | minutes | F4 |
| `product.reg_down.duration_rt_min` | Real-time continuous-energy duration of reg_down. | minutes | F4 |
| `reserves.as.region.system.min_pct_of_expanded` | System Region minimum AS procurement, percent of the Expanded System Region requirement. | % | F4 |
| `reserves.as.sub_region_count` | Number of AS Sub-Regions besides the Expanded System and System Regions. | count | F4 |
| `reserves.reg_mileage.enforced_region` | Region where regulation mileage requirements are enforced. | text | F4 |
| `reserves.as.region_price_rule` | How an ASMP combines the shadow prices of the AS regions. | text | F4 |

## `penalties.csv`

Scheduling-run and pricing-run penalty parameters, the soft/hard regime switch and the relaxation thresholds. 298 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `penalty.ifm.energy_balance.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: market energy balance. | $/MWh | F6, F5 |
| `penalty.ifm.energy_balance.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: market energy balance. | $/MWh | F6, F5 |
| `penalty.ifm.energy_balance.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: market energy balance. | $/MWh | F6, F5 |
| `penalty.ifm.energy_balance.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: market energy balance. | $/MWh | F6, F5 |
| `penalty.ifm.intertie_scheduling.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ifm.intertie_scheduling.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ifm.intertie_scheduling.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ifm.intertie_scheduling.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ifm.gas_burn_nomogram.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.gas_burn_nomogram.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.gas_burn_nomogram.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.gas_burn_nomogram.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.lrmr_predispatch_curtailment_supply.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: legacy reliability must-run pre-dispatch curtailment (supply). | $/MWh | F6, F5 |
| `penalty.ifm.lrmr_predispatch_curtailment_supply.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: legacy reliability must-run pre-dispatch curtailment (supply). | $/MWh | F6, F5 |
| `penalty.ifm.lrmr_predispatch_curtailment_supply.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: legacy reliability must-run pre-dispatch curtailment (supply). | $/MWh | F6, F5 |
| `penalty.ifm.lrmr_predispatch_curtailment_supply.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: legacy reliability must-run pre-dispatch curtailment (supply). | $/MWh | F6, F5 |
| `penalty.ifm.pseudo_tie_layoff_energy.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.ifm.pseudo_tie_layoff_energy.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.ifm.pseudo_tie_layoff_energy.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.ifm.pseudo_tie_layoff_energy.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.ifm.transmission_branch_corridor_nomogram.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: transmission constraint: branch, corridor, nomogram (base and contingency). | $/MWh | F6, F5 |
| `penalty.ifm.transmission_branch_corridor_nomogram.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: transmission constraint: branch, corridor, nomogram (base and contingency). | $/MWh | F6, F5 |
| `penalty.ifm.transmission_branch_corridor_nomogram.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: transmission constraint: branch, corridor, nomogram (base and contingency). | $/MWh | F6, F5 |
| `penalty.ifm.transmission_branch_corridor_nomogram.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: transmission constraint: branch, corridor, nomogram (base and contingency). | $/MWh | F6, F5 |
| `penalty.ifm.generation_nomogram.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: generation nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.generation_nomogram.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: generation nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.generation_nomogram.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: generation nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.generation_nomogram.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: generation nomogram. | $/MWh | F6, F5 |
| `penalty.ifm.transformer.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: transformer transmission constraint. | $/MWh | F6, F5 |
| `penalty.ifm.transformer.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: transformer transmission constraint. | $/MWh | F6, F5 |
| `penalty.ifm.transformer.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: transformer transmission constraint. | $/MWh | F6, F5 |
| `penalty.ifm.transformer.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: transformer transmission constraint. | $/MWh | F6, F5 |
| `penalty.ifm.extremely_long_commitment.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: extremely long start commitment. | $/MWh | F6, F5 |
| `penalty.ifm.extremely_long_commitment.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: extremely long start commitment. | $/MWh | F6, F5 |
| `penalty.ifm.extremely_long_commitment.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: extremely long start commitment. | $/MWh | F6, F5 |
| `penalty.ifm.extremely_long_commitment.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: extremely long start commitment. | $/MWh | F6, F5 |
| `penalty.ifm.load_serving_generator.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: load-serving generator supply priority. | $/MWh | F6, F5 |
| `penalty.ifm.load_serving_generator.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: load-serving generator supply priority. | $/MWh | F6, F5 |
| `penalty.ifm.load_serving_generator.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: load-serving generator supply priority. | $/MWh | F6, F5 |
| `penalty.ifm.load_serving_generator.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: load-serving generator supply priority. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_reg.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_reg.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_reg.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_reg.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_spin.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_spin.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_spin.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_spin.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_non_spin.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_non_spin.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_non_spin.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_min_non_spin.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.as_max_upward.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.ifm.as_max_upward.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.ifm.as_max_upward.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.ifm.as_max_upward.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.ifm.energy_limit_daily.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: energy limit for daily constraint quantities. | $/MWh | F6, F5 |
| `penalty.ifm.energy_limit_daily.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: energy limit for daily constraint quantities. | $/MWh | F6, F5 |
| `penalty.ifm.energy_limit_daily.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: energy limit for daily constraint quantities. | $/MWh | F6, F5 |
| `penalty.ifm.energy_limit_daily.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: energy limit for daily constraint quantities. | $/MWh | F6, F5 |
| `penalty.ifm.reg_mileage_min.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: regulation mileage up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.reg_mileage_min.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: regulation mileage up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.reg_mileage_min.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: regulation mileage up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.reg_mileage_min.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: regulation mileage up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.ifm.convergence_nodal_group.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: convergence bid nodal group constraint. | $/MWh | F6, F5 |
| `penalty.ifm.convergence_nodal_group.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: convergence bid nodal group constraint. | $/MWh | F6, F5 |
| `penalty.ifm.convergence_nodal_group.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: convergence bid nodal group constraint. | $/MWh | F6, F5 |
| `penalty.ifm.convergence_nodal_group.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: convergence bid nodal group constraint. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_demand_and_ra_exports.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: self-scheduled CAISO demand and exports using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_demand_and_ra_exports.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: self-scheduled CAISO demand and exports using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_demand_and_ra_exports.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: self-scheduled CAISO demand and exports using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_demand_and_ra_exports.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: self-scheduled CAISO demand and exports using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_exports_non_ra.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_exports_non_ra.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_exports_non_ra.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.selfsched_exports_non_ra.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ifm.regulatory_must_run_supply.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.ifm.regulatory_must_run_supply.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.ifm.regulatory_must_run_supply.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.ifm.regulatory_must_run_supply.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.ifm.price_taker_import_selfsched.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: import price-taker self-schedule (and high-priority wheel import leg). | $/MWh | F6, F5 |
| `penalty.ifm.price_taker_import_selfsched.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: import price-taker self-schedule (and high-priority wheel import leg). | $/MWh | F6, F5 |
| `penalty.ifm.price_taker_import_selfsched.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: import price-taker self-schedule (and high-priority wheel import leg). | $/MWh | F6, F5 |
| `penalty.ifm.price_taker_import_selfsched.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: import price-taker self-schedule (and high-priority wheel import leg). | $/MWh | F6, F5 |
| `penalty.ifm.master_acc.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.master_acc.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.master_acc.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.master_acc.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.sub_acc.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.sub_acc.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.sub_acc.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.sub_acc.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.ifm.oatt_transmission_rights.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.ifm.oatt_transmission_rights.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.ifm.oatt_transmission_rights.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.ifm.oatt_transmission_rights.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.ifm.ghg_net_import_allocation.scheduling.cap1000` | IFM scheduling-run penalty, cap1000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.ifm.ghg_net_import_allocation.pricing.cap1000` | IFM pricing-run penalty, cap1000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.ifm.ghg_net_import_allocation.scheduling.cap2000` | IFM scheduling-run penalty, cap2000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.ifm.ghg_net_import_allocation.pricing.cap2000` | IFM pricing-run penalty, cap2000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.ruc.intertie_scheduling.scheduling` | RUC scheduling-run penalty: RUC intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ruc.intertie_scheduling.pricing` | RUC pricing-run penalty: RUC intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.ruc.energy_balance_under_procurement.scheduling` | RUC scheduling-run penalty: RUC energy balance under-procurement. | $/MWh | F6, F5 |
| `penalty.ruc.energy_balance_under_procurement.pricing` | RUC pricing-run penalty: RUC energy balance under-procurement. | $/MWh | F6, F5 |
| `penalty.ruc.selfsched_exports_ifm_cleared_non_ra.scheduling` | RUC scheduling-run penalty: IFM-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ruc.selfsched_exports_ifm_cleared_non_ra.pricing` | RUC pricing-run penalty: IFM-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.ruc.transmission_branch_corridor_nomogram.scheduling` | RUC scheduling-run penalty: RUC transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.ruc.transmission_branch_corridor_nomogram.pricing` | RUC pricing-run penalty: RUC transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.ruc.gas_burn_nomogram.scheduling` | RUC scheduling-run penalty: RUC gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ruc.gas_burn_nomogram.pricing` | RUC pricing-run penalty: RUC gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.ruc.max_energy_limit.scheduling` | RUC scheduling-run penalty: maximum energy limit in RUC schedule. | $/MWh | F6, F5 |
| `penalty.ruc.max_energy_limit.pricing` | RUC pricing-run penalty: maximum energy limit in RUC schedule. | $/MWh | F6, F5 |
| `penalty.ruc.quick_start_limit.scheduling` | RUC scheduling-run penalty: limit on quick-start capacity scheduled in RUC. | $/MWh | F6, F5 |
| `penalty.ruc.quick_start_limit.pricing` | RUC pricing-run penalty: limit on quick-start capacity scheduled in RUC. | $/MWh | F6, F5 |
| `penalty.ruc.energy_balance_over_procurement.scheduling` | RUC scheduling-run penalty: RUC energy balance over-procurement. | $/MWh | F6, F5 |
| `penalty.ruc.energy_balance_over_procurement.pricing` | RUC pricing-run penalty: RUC energy balance over-procurement. | $/MWh | F6, F5 |
| `penalty.ruc.price_taker_ifm_supply.scheduling` | RUC scheduling-run penalty: IFM-cleared price-taker supply self-schedules. | $/MWh | F6, F5 |
| `penalty.ruc.price_taker_ifm_supply.pricing` | RUC pricing-run penalty: IFM-cleared price-taker supply self-schedules. | $/MWh | F6, F5 |
| `penalty.rtm.energy_balance.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM energy balance and load curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.energy_balance.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM energy balance and load curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.energy_balance.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM energy balance and load curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.energy_balance.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM energy balance and load curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.intertie_scheduling.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.rtm.intertie_scheduling.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.rtm.intertie_scheduling.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.rtm.intertie_scheduling.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM intertie scheduling constraint. | $/MWh | F6, F5 |
| `penalty.rtm.gas_burn_nomogram.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.gas_burn_nomogram.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.gas_burn_nomogram.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.gas_burn_nomogram.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM gas-burn nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.lrmr_exceptional_dispatch_supply.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: legacy reliability must-run pre-dispatch curtailment and exceptional dispatch supply. | $/MWh | F6, F5 |
| `penalty.rtm.lrmr_exceptional_dispatch_supply.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: legacy reliability must-run pre-dispatch curtailment and exceptional dispatch supply. | $/MWh | F6, F5 |
| `penalty.rtm.lrmr_exceptional_dispatch_supply.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: legacy reliability must-run pre-dispatch curtailment and exceptional dispatch supply. | $/MWh | F6, F5 |
| `penalty.rtm.lrmr_exceptional_dispatch_supply.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: legacy reliability must-run pre-dispatch curtailment and exceptional dispatch supply. | $/MWh | F6, F5 |
| `penalty.rtm.pseudo_tie_layoff_energy.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.rtm.pseudo_tie_layoff_energy.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.rtm.pseudo_tie_layoff_energy.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.rtm.pseudo_tie_layoff_energy.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: pseudo-tie layoff energy. | $/MWh | F6, F5 |
| `penalty.rtm.transmission_branch_corridor_nomogram.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM internal transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.transmission_branch_corridor_nomogram.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM internal transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.transmission_branch_corridor_nomogram.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM internal transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.transmission_branch_corridor_nomogram.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM internal transmission constraint: branch, corridor, nomogram. | $/MWh | F6, F5 |
| `penalty.rtm.tor_supply_selfsched.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: real-time TOR supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.tor_supply_selfsched.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: real-time TOR supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.tor_supply_selfsched.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: real-time TOR supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.tor_supply_selfsched.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: real-time TOR supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_reg.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_reg.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_reg.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_reg.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM AS region regulation up/down minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_spin.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_spin.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_spin.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_spin.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM AS region spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_non_spin.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_non_spin.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_non_spin.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_min_non_spin.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM AS region non-spinning minimum requirement. | $/MWh | F6, F5 |
| `penalty.rtm.as_max_upward.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RTM AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.rtm.as_max_upward.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RTM AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.rtm.as_max_upward.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RTM AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.rtm.as_max_upward.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RTM AS region maximum limit on upward services. | $/MWh | F6, F5 |
| `penalty.rtm.ruc_selfsched_exports_non_ra.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: RUC-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.ruc_selfsched_exports_non_ra.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: RUC-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.ruc_selfsched_exports_non_ra.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: RUC-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.ruc_selfsched_exports_non_ra.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: RUC-cleared self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.selfsched_exports_non_ra.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.selfsched_exports_non_ra.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.selfsched_exports_non_ra.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.selfsched_exports_non_ra.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: self-scheduled exports not using identified non-RA capacity. | $/MWh | F6, F5 |
| `penalty.rtm.regulatory_must_run_supply.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.regulatory_must_run_supply.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.regulatory_must_run_supply.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.regulatory_must_run_supply.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: regulatory must-run and must-take supply curtailment. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_supply_selfsched.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: real-time price-taker supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_supply_selfsched.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: real-time price-taker supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_supply_selfsched.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: real-time price-taker supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_supply_selfsched.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: real-time price-taker supply self-schedule. | $/MWh | F6, F5 |
| `penalty.rtm.eim_transfer_constraint.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: WEIM transfer constraint. | $/MWh | F6, F5 |
| `penalty.rtm.eim_transfer_constraint.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: WEIM transfer constraint. | $/MWh | F6, F5 |
| `penalty.rtm.eim_transfer_constraint.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: WEIM transfer constraint. | $/MWh | F6, F5 |
| `penalty.rtm.eim_transfer_constraint.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: WEIM transfer constraint. | $/MWh | F6, F5 |
| `penalty.rtm.eim_incremental_flow.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: WEIM incremental flow and WEIM area total flow (entitlement rate of change). | $/MWh | F6, F5 |
| `penalty.rtm.eim_incremental_flow.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: WEIM incremental flow and WEIM area total flow (entitlement rate of change). | $/MWh | F6, F5 |
| `penalty.rtm.eim_incremental_flow.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: WEIM incremental flow and WEIM area total flow (entitlement rate of change). | $/MWh | F6, F5 |
| `penalty.rtm.eim_incremental_flow.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: WEIM incremental flow and WEIM area total flow (entitlement rate of change). | $/MWh | F6, F5 |
| `penalty.rtm.hasp_as_energy_range_protection.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: HASP AS resource protection of energy bid range. | $/MWh | F6, F5 |
| `penalty.rtm.hasp_as_energy_range_protection.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: HASP AS resource protection of energy bid range. | $/MWh | F6, F5 |
| `penalty.rtm.hasp_as_energy_range_protection.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: HASP AS resource protection of energy bid range. | $/MWh | F6, F5 |
| `penalty.rtm.hasp_as_energy_range_protection.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: HASP AS resource protection of energy bid range. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: exceptional dispatch. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: exceptional dispatch. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: exceptional dispatch. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: exceptional dispatch. | $/MWh | F6, F5 |
| `penalty.rtm.load_serving_generator.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: load-serving generator supply priority. Sign unresolved: printed positive in the RTM table, negative in the IFM table; see the row's note. | $/MWh | F6, F5 |
| `penalty.rtm.load_serving_generator.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: load-serving generator supply priority. Sign unresolved: printed positive in the RTM table, negative in the IFM table; see the row's note. | $/MWh | F6, F5 |
| `penalty.rtm.load_serving_generator.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: load-serving generator supply priority. Sign unresolved: printed positive in the RTM table, negative in the IFM table; see the row's note. | $/MWh | F6, F5 |
| `penalty.rtm.load_serving_generator.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: load-serving generator supply priority. Sign unresolved: printed positive in the RTM table, negative in the IFM table; see the row's note. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch_tie_generators.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: exceptional dispatch for tie generators. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch_tie_generators.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: exceptional dispatch for tie generators. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch_tie_generators.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: exceptional dispatch for tie generators. | $/MWh | F6, F5 |
| `penalty.rtm.exceptional_dispatch_tie_generators.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: exceptional dispatch for tie generators. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_exports.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: WEIM base-scheduled exports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_exports.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: WEIM base-scheduled exports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_exports.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: WEIM base-scheduled exports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_exports.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: WEIM base-scheduled exports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_exports.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: tagged quantity for exports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_exports.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: tagged quantity for exports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_exports.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: tagged quantity for exports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_exports.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: tagged quantity for exports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_imports.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: WEIM base-scheduled imports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_imports.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: WEIM base-scheduled imports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_imports.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: WEIM base-scheduled imports. | $/MWh | F6, F5 |
| `penalty.rtm.eim_base_scheduled_imports.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: WEIM base-scheduled imports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_imports.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: tagged quantity for imports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_imports.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: tagged quantity for imports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_imports.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: tagged quantity for imports. | $/MWh | F6, F5 |
| `penalty.rtm.tagged_imports.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: tagged quantity for imports. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_with_ruc.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: real-time price-taker import self-schedule with RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_with_ruc.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: real-time price-taker import self-schedule with RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_with_ruc.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: real-time price-taker import self-schedule with RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_with_ruc.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: real-time price-taker import self-schedule with RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_without_ruc.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: real-time price-taker import self-schedule without RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_without_ruc.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: real-time price-taker import self-schedule without RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_without_ruc.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: real-time price-taker import self-schedule without RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.price_taker_import_without_ruc.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: real-time price-taker import self-schedule without RUC schedule. | $/MWh | F6, F5 |
| `penalty.rtm.contingent_operating_reserves_release.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: contingent operating reserves release for energy. | $/MWh | F6, F5 |
| `penalty.rtm.contingent_operating_reserves_release.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: contingent operating reserves release for energy. | $/MWh | F6, F5 |
| `penalty.rtm.contingent_operating_reserves_release.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: contingent operating reserves release for energy. | $/MWh | F6, F5 |
| `penalty.rtm.contingent_operating_reserves_release.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: contingent operating reserves release for energy. | $/MWh | F6, F5 |
| `penalty.rtm.hourly_proxy_demand.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: hourly proxy demand resource protection. | $/MWh | F6, F5 |
| `penalty.rtm.hourly_proxy_demand.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: hourly proxy demand resource protection. | $/MWh | F6, F5 |
| `penalty.rtm.hourly_proxy_demand.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: hourly proxy demand resource protection. | $/MWh | F6, F5 |
| `penalty.rtm.hourly_proxy_demand.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: hourly proxy demand resource protection. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_instruction.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: metered sub-system load-following instruction. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_instruction.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: metered sub-system load-following instruction. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_instruction.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: metered sub-system load-following instruction. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_instruction.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: metered sub-system load-following instruction. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_down.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: metered sub-system load-following down capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_down.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: metered sub-system load-following down capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_down.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: metered sub-system load-following down capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_down.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: metered sub-system load-following down capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_up.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: metered sub-system load-following up capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_up.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: metered sub-system load-following up capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_up.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: metered sub-system load-following up capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.mss_load_following_up.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: metered sub-system load-following up capacity reservation. | $/MWh | F6, F5 |
| `penalty.rtm.master_acc.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.master_acc.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.master_acc.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.master_acc.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: master or stand-alone aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.sub_acc.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.sub_acc.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.sub_acc.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.sub_acc.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: subordinate aggregate capability constraint. | $/MWh | F6, F5 |
| `penalty.rtm.oatt_transmission_rights.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.rtm.oatt_transmission_rights.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.rtm.oatt_transmission_rights.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.rtm.oatt_transmission_rights.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: open access transmission tariff service rights under EDAM. | $/MWh | F6, F5 |
| `penalty.rtm.ghg_net_import_allocation.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.rtm.ghg_net_import_allocation.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.rtm.ghg_net_import_allocation.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.rtm.ghg_net_import_allocation.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: GHG net import allocation constraint. | $/MWh | F6, F5 |
| `penalty.rtm.system_power_balance_under.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: system power balance constraint, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_under.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: system power balance constraint, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_under.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: system power balance constraint, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_under.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: system power balance constraint, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_over.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: system power balance constraint, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_over.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: system power balance constraint, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_over.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: system power balance constraint, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.system_power_balance_over.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: system power balance constraint, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_under.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: individual WEIM-area power balance, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_under.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: individual WEIM-area power balance, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_under.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: individual WEIM-area power balance, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_under.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: individual WEIM-area power balance, under-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_over.scheduling.cap1000` | RTM scheduling-run penalty, cap1000 basis: individual WEIM-area power balance, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_over.pricing.cap1000` | RTM pricing-run penalty, cap1000 basis: individual WEIM-area power balance, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_over.scheduling.cap2000` | RTM scheduling-run penalty, cap2000 basis: individual WEIM-area power balance, over-supply side. | $/MWh | F6, F5, F3 |
| `penalty.rtm.weim_power_balance_over.pricing.cap2000` | RTM pricing-run penalty, cap2000 basis: individual WEIM-area power balance, over-supply side. | $/MWh | F6, F5, F3 |
| `regime.hard_cap.trigger.cost_verified_bid_above` | Bid level (the soft cap) above which an accepted bid triggers the hard-cap parameter regime. | $/MWh | F5, F6 |
| `regime.hard_cap.trigger.max_import_bid_price_above` | Maximum Import Bid Price level that triggers the hard-cap regime. | $/MWh | F5, F6, F11 |
| `regime.hard_cap.scope_if_ifm_trigger` | Scope of the hard-cap regime when it is triggered in the IFM. | text | F5 |
| `regime.hard_cap.scope_if_rtm_only` | Scope of the hard-cap regime when it is triggered only in the RTM. | text | F5 |
| `regime.pricing_run.slack_range` | How the pricing run bounds relaxation slack. | text | F5, F6 |
| `solver.quadratic_slack_weight` | Weight on quadratic slack variables in the cost-minimisation problem. | unitless | F6, F5 |
| `solver.minimum_effectiveness_threshold_pct` | Minimum effectiveness (shift factor) for a resource to be re-dispatched against a congested constraint. | % | F6, F10, F15 |
| `regime.constraint_relaxation_threshold.CAISO` | Constraint relaxation threshold, CAISO. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.AZPS` | Constraint relaxation threshold, AZPS. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.BANC` | Constraint relaxation threshold, BANC. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.BCHA` | Constraint relaxation threshold, BCHA. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.IPCO` | Constraint relaxation threshold, IPCO. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.NEVP` | Constraint relaxation threshold, NEVP. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.PACE` | Constraint relaxation threshold, PACE. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.PACW` | Constraint relaxation threshold, PACW. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.PGE` | Constraint relaxation threshold, PGE. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.PSEI` | Constraint relaxation threshold, PSEI. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.SCL` | Constraint relaxation threshold, SCL. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.SRP` | Constraint relaxation threshold, SRP. | MW | F5, F6 |
| `regime.constraint_relaxation_threshold.formula` | Formula for each BAA's constraint relaxation threshold. | MW | F5, F6 |

## `losses.csv`

Marginal-loss method: reference buses and definitions. 11 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `losses.reference.energy` | Reference bus for energy LMPs. | text | F2, F10 |
| `losses.reference.iru` | Reference bus for Locational IRU price. | text | F2, F4 |
| `losses.reference.ird` | Reference bus for Locational IRD price. | text | F2, F4 |
| `losses.reference.rc` | Reference bus for Locational RCU and RCD prices. | text | F2, F4 |
| `losses.dc_fallback` | Loss treatment when the market solves a DC power flow. | text | F2 |
| `losses.mcl.formula` | Definition of the marginal cost of losses component. | text | F2, F1, F14 |
| `losses.nsi_held_fixed` | Net scheduled interchange held fixed in loss sensitivities. | bool | F2 |
| `losses.tsr.mcl_rule` | MCL assigned to the TSR pair of a market transfer. | text | F2, F3 |
| `losses.outside_market_area` | Treatment of losses outside the Market Area. | text | F2, F11 |
| `losses.ir.mcl_component` | Whether IRU/IRD locational prices carry a loss component. | bool | F2, F4 |
| `losses.rc.mcl_component` | Whether RCU/RCD locational prices carry a loss component. | bool | F2, F4 |

## `components.csv`

LMP, IR and RC price components, their signs, the E0 identity tolerance and the DAM GHG-component switch. 18 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `component.ir.price_parts` | Components of the locational IRU/IRD price. | list | F1, F4 |
| `component.rc.price_parts` | Components of the locational RCU/RCD price. | list | F1, F4 |
| `component.dam.MGHG.nonzero_possible` | DAM GHG component is identically zero (pre-EDAM). (2 dated rows) | bool | F1, F18 |
| `component.source.dam_lmp` | OASIS report of the day-ahead LMP source `dam_lmp`. | text | F1, F19 |
| `component.source.hasp_lmp` | OASIS report of the HASP LMP source `hasp_lmp`. | text | F1, F19 |
| `component.source.fmm_lmp` | OASIS report of the fifteen-minute-market LMP source `fmm_lmp`. | text | F1, F19 |
| `component.source.rtd_lmp` | OASIS report of the five-minute RTD LMP source `rtd_lmp`. | text | F1, F19 |
| `component.oasis_item.lmp` | OASIS data item (XML_DATA_ITEM) of the published LMP total. | text | F1 |
| `component.oasis_item.MCE` | OASIS data item of the energy component. | text | F1 |
| `component.oasis_item.MCC` | OASIS data item of the congestion component. | text | F1 |
| `component.oasis_item.MCL` | OASIS data item of the loss component. | text | F1 |
| `component.oasis_item.MGHG` | OASIS data item of the GHG component. | text | F1 |

## `ghg.csv`

GHG regulation areas and the GHG price component rules. 5 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `ghg.region.CA.dam_active` | California GHG regulation area modelled in the day-ahead market. | bool | F22, F1 |
| `ghg.region.CA.rtm_active` | California GHG regulation area modelled in FMM and RTD. | bool | F22, F1 |
| `ghg.region.WA.active` | Washington GHG regulation area in force. | bool | F22, F1, F18 |
| `ghg.mghg.rule` | How the GHG price component is formed. | text | F22, F1 |
| `ghg.net_export_constraint.in_tariff` | GHG net export constraint is part of the real-time tariff (effective date open). | bool | F22, F5 |

## `aggregates.csv`

Aggregate pricing: effectiveness thresholds, how hubs and LAPs are priced and weighted, and the id suffix OASIS files use.
No pricing-node, hub or LAP id is listed: those come from your own ATL_APNODE file. 7 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `aggregate.effectiveness_threshold.hub_and_dlap` | Effectiveness threshold for trading hubs and default LAPs. | % | F10 |
| `aggregate.effectiveness_threshold.other_nodes` | Effectiveness threshold for all other nodes. | % | F10 |
| `aggregate.price_method` | How aggregate (APNode) prices are formed. | text | F10 |
| `aggregate.hub.zone_generation_hubs` | The Existing Zones whose generation trading hubs the tariff defines. | list | F10 |
| `aggregate.hub.weight_rule` | Weighting rule of the Existing Zone Generation trading hubs. | text | F10 |
| `aggregate.baa_hub.weight_rule` | Weighting rule of the per-BAA generation hubs. | text | F10 |

## `interchange.csv`

Market Area, transfers between BAAs, intertie scheduling and virtual-bid locations. 10 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `interchange.market_area` | Definition of the Market Area. | text | F3, F11 |
| `interchange.constraints_outside_market_area_enforced` | Whether transmission constraints outside the Market Area are enforced. | bool | F11, F3 |
| `interchange.edam_transfer.modelled_as` | How a market transfer between two BAAs is modelled. | text | F3 |
| `interchange.edam_transfer.optimized_products` | Products whose transfers the IFM optimises. | list | F3, F4 |
| `interchange.edam_transfer.as_declared_not_optimized` | AS transfers are declared, not optimised, in the IFM. | bool | F3, F4 |
| `interchange.transfer.mec_rent_allocation` | Pointer to the allocation of transfer rents. | text | F3, F16 |
| `interchange.hasp.block_resolution` | Resolution of intertie scheduling by market run. | text | F11, F9 |
| `interchange.hasp.schedule_publication_lead_min` | HASP schedule publication lead. | minutes | F16 |
| `interchange.max_import_bid_price.role` | Role of the Maximum Import Bid Price. | text | F11, F5 |
| `interchange.virtual_bids.at_scheduling_points` | Virtual bidding at scheduling points. | bool | F11, F21 |

## `mitigation.csv`

Market power mitigation (DCPA), default energy bids, bid adders, default availability bids. 18 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `mitigation.dcpa.pivotal_portfolios` | Number of potentially pivotal portfolios removed in the DCPA. | count | F15 |
| `mitigation.dcpa.scenarios_ifm` | Scenarios assessed by the day-ahead DCPA. | list | F15, F4 |
| `mitigation.default_competitive_path.min_congested_hours` | Default competitive path test: congested hours. | hours | F15 |
| `mitigation.default_competitive_path.min_competitive_share_pct` | Default competitive path test: share found competitive. | % | F15 |
| `mitigation.default_competitive_path.lookback_trading_days` | Default competitive path test: look-back. | days | F15 |
| `mitigation.deb.multiplier` | Default energy bid multiplier. | fraction | F15, F21 |
| `mitigation.deb.default_rank_order` | Default order of default-energy-bid options. | list | F15 |
| `mitigation.deb.cap` | Ceiling on default energy bids. | text | F15, F21 |
| `mitigation.deb.lmp_option.quantile` | LMP-option default energy bid: quantile of LMPs. | fraction | F15 |
| `mitigation.deb.lmp_option.lookback_days` | LMP-option default energy bid: look-back. | days | F15 |
| `mitigation.deb.new_resource_restricted_days` | Days after a resource change when the LMP option is unavailable. | days | F15 |
| `mitigation.deb.storage_option.adder_pct` | Storage default energy bid adder. | % | F15 |
| `mitigation.deb.adder_cap_above_1000` | Cap on DEB adders when the DEB exceeds $1,000. | $/MWh | F15 |
| `mitigation.bid_adder.default` | Default frequently-mitigated-unit bid adder. | $/MWh | F15 |
| `mitigation.bid_adder.min_mitigation_frequency_pct` | Bid adder eligibility: mitigation frequency. | % | F15 |
| `mitigation.availability_bid.iru_rcu_default` | Default availability bid for IRU and RCU (mitigation reference). | $/MWh | F15, F4 |
| `mitigation.rtm.advisory_intervals` | RTD advisory intervals covered by the real-time DCPA. | count | F15, F9 |
| `mitigation.mitigated_bid_formula` | Exact mitigated-bid rule. | text | F15 |

## `settlement.csv`

Settlement intervals, virtual-bid settlement, hourly real-time LAP price, surcharges. 14 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `settlement.dam.interval_min` | Day-ahead market interval. | minutes | F16 |
| `settlement.fmm.interval_min` | FMM settlement interval. | minutes | F16 |
| `settlement.rtd.interval_min` | RTD settlement interval. | minutes | F16 |
| `settlement.dlap.rt_hourly.fmm_intervals` | FMM intervals in the hourly real-time DLAP price. | count | F16, F10 |
| `settlement.dlap.rt_hourly.rtd_intervals` | RTD intervals in the hourly real-time DLAP price. | count | F16, F10 |
| `settlement.dlap.rt_hourly.components` | LMP components blended in the hourly real-time LAP price. | list | F16, F1 |
| `settlement.dlap.rt_hourly.weights` | Weights of the hourly real-time LAP price. | text | F16, F10 |
| `settlement.virtual.da_leg` | Day-ahead leg of a virtual award. | text | F21, F16 |
| `settlement.virtual.rt_leg` | Real-time leg of a virtual supply award. | text | F21, F16 |
| `settlement.virtual.rtm_considered` | Whether virtual bids enter RUC and the RTM. | bool | F21, F8 |
| `settlement.weim_assistance_energy_transfer_surcharge.soft` | WEIM assistance energy transfer surcharge, soft regime. | $/MWh | F16 |
| `settlement.weim_assistance_energy_transfer_surcharge.hard` | WEIM assistance energy transfer surcharge, hard regime. | $/MWh | F16 |
| `settlement.commitment_cost_recovery` | How commitment costs are recovered (no fast-start pricing). | text | F7 |
| `settlement.fast_start_pricing` | Fast-start or extended pricing exists. | bool | F7 |

## `timeline.csv`

Market process cadence, horizons, bid closes, time base, dated BPM change markers. 18 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `dam.bid_close_local` | Day-ahead bid close, Pacific time. | hh:mm America/Los_Angeles | F16, F8 |
| `dam.edam_rse.advisory_runs_local` | Advisory EDAM RSE run times. | hh:mm America/Los_Angeles | F8 |
| `dam.horizon_hours` | Day-ahead optimisation horizon. | hours | F8, F16 |
| `dam.passes` | Order of day-ahead passes: `edam_rse` (EDAM BAAs only), `ifm_mpm`, `ifm`, `ruc_mpm`, `ruc` (the names `market.py` builds; Tariff 31 and 33.31.1). | list | F8 |
| `rtm.bid_close_minutes_before_hour` | Real-time market bid close before the trading hour. | minutes | F16 |
| `rtm.rtuc.periodicity_min` | RTUC/FMM run cadence. | minutes | F9, F16 |
| `rtm.hasp.periodicity_min` | HASP cadence. | minutes | F9, F11 |
| `rtm.stuc.periodicity_min` | STUC cadence. | minutes | F9 |
| `rtm.stuc.horizon_min` | STUC horizon. | minutes | F9 |
| `rtm.rtd.periodicity_min` | RTD run cadence. | minutes | F9, F16 |
| `rtm.rtd.horizon_max_min` | Maximum RTD look-ahead horizon. | minutes | F9 |
| `rtm.rtd.intervals_max` | Maximum RTD intervals in the rolling horizon. | count | F9 |
| `time.oasis_base` | OASIS time base. | text | F16, F19 |
| `event.bpm_prr1478_spin_50pct_removed` | Dated marker: the 50% spinning share of contingency reserves was removed. | date | F4, F18 |
| `event.bpm_prr1473_flexible_ramp_deliverability` | Dated marker: flexible ramp nodal deliverability. | date | F4, F18 |
| `event.bpm_prr1552_frp_regression_days` | Dated marker: FRP regression window clarification. | date | F18 |
| `rtm.passes` | Real-time chain, in order. | list | F5, F9 |

## `footprint.csv`

WEIM and EDAM membership by date (from Western Energy Markets' public pages), the per-BAA `Area.active` rows, planned entries, DAME go-live, Price Formation Enhancements markers. 64 keys.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `weim.market.start` | Western EIM operating. | bool | F18, F3 |
| `weim.member.AVA` | AVA participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.AVRN` | AVRN participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.AZPS` | AZPS participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.BANC` | BANC participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.BCHA` | BCHA participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.BHBA` | BHBA participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.BPAT` | BPAT participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.EPE` | EPE participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.GWA` | GWA participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.IPCO` | IPCO participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.LADWP` | LADWP participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.NEVP` | NEVP participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.NWMT` | NWMT participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.PACE` | PACE participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.PACW` | PACW participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.PGE` | PGE participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.PNM` | PNM participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.PSEI` | PSEI participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.SCL` | SCL participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.SRP` | SRP participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.TEPC` | TEPC participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.TIDC` | TIDC participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.TPWR` | TPWR participates in WEIM from this date. | bool | F3, F18, F20 |
| `weim.member.WALC` | WALC participates in WEIM from this date. | bool | F3, F18, F20 |
| `area.active.CISO` | The processes CISO clears in on a day (true for every process, or a list), for `Area.active`. | bool | F3 |
| `area.active.AVA` | The processes AVA clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.AVRN` | The processes AVRN clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.AZPS` | The processes AZPS clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.BANC` | The processes BANC clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.BCHA` | The processes BCHA clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.BHBA` | The processes BHBA clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.BPAT` | The processes BPAT clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.EPE` | The processes EPE clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.GWA` | The processes GWA clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.IPCO` | The processes IPCO clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.LADWP` | The processes LADWP clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.NEVP` | The processes NEVP clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.NWMT` | The processes NWMT clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.PACE` | The processes PACE clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.PACW` | The processes PACW clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.PGE` | The processes PGE clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.PNM` | The processes PNM clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.PSEI` | The processes PSEI clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.SCL` | The processes SCL clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.SRP` | The processes SRP clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.TEPC` | The processes TEPC clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.TIDC` | The processes TIDC clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.TPWR` | The processes TPWR clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `area.active.WALC` | The processes WALC clears in on a day (true for every process, or a list), for `Area.active`. | list | F3 |
| `edam.member.CISO` | CISO participates in the day-ahead market (EDAM). | bool | F3, F8, F18 |
| `edam.member.PACE` | PACE participates in the day-ahead market (EDAM). | bool | F3, F8, F18 |
| `edam.member.PACW` | PACW participates in the day-ahead market (EDAM). | bool | F3, F8, F18 |
| `edam.member.PGE` | PGE participates in the day-ahead market (EDAM). | bool | F3, F8, F18 |
| `edam.planned_entry_year.BANC` | Announced EDAM entry year for BANC. | year | F18, F3 |
| `edam.planned_entry_year.LADWP` | Announced EDAM entry year for LADWP. | year | F18, F3 |
| `edam.planned_entry_year.PNM` | Announced EDAM entry year for PNM. | year | F18, F3 |
| `edam.planned_entry_year.TIDC` | Announced EDAM entry year for TIDC. | year | F18, F3 |
| `edam.planned_entry_year.IID` | Announced EDAM entry year for IID. | year | F18, F3 |
| `edam.planned_entry_year.NEVP` | Announced EDAM entry year for NEVP. | year | F18, F3 |
| `edam.planned_entry_year.GWA` | Announced EDAM entry year for GWA. | year | F18, F3 |
| `dame.active` | DAME products (IR, RC) are in force. | bool | F4, F8, F18 |
| `pfe.phase1.effective_trade_date` | Price Formation Enhancements phase 1 effective date. | date | F18 |
| `pfe.phase2.status` | Status of Price Formation Enhancements phase 2. | text | F18, F15, F4 |

## `data_access.csv`

OASIS file facts the readers need (error codes, masked-bid layout), offer-disclosure lags and the data terms. 13 keys.

**Chat LMP's own status, not CAISO rules:** `terms.commercial_or_public_use` and `data.policy.masked_offer_identity_resolution` record Chat LMP's own choices (whether commercial use or redistribution of OASIS content is allowed is not decided; masked offers are never attributed to a unit or a location); read them as status. `terms.use`, `terms.prohibited_use` and `terms.reproduction` are CAISO's own terms. Nothing here configures an automated download: the package never contacts OASIS.

| Key | Meaning | Unit | Features |
|---|---|---|---|
| `data.pub_bid.lag_days` | Offer disclosure lag for masked public bids. | days | F19, F12 |
| `data.pub_cb_bid.lag_days` | Lag of masked virtual-bid publication. | days | F19, F12 |
| `data.policy.masked_offer_identity_resolution` | Policy on re-identifying masked offers. | text | F12 |
| `terms.use` | Permitted use of CAISO data and documents. | text | F19 |
| `terms.prohibited_use` | Prohibited uses of the CAISO API. | text | F19 |
| `terms.reproduction` | CAISO's terms on copying and republishing its material. | text | F19 |
| `terms.commercial_or_public_use` | Status of commercial or public use of CAISO data. | text | F19 |
| `data.raw_files.commit_to_repo` | Raw market files are never committed. | bool | F19 |

## Gaps the Market definition found

What `src/chatlmp_caiso/market.py` and the rule modules needed and the tables do not (yet) hold. Each is either an assumption written in the code (named here) or a stub that raises `NeedsEngine`. Open items H1 to H16 are in `docs/sources.md`.

| Gap | Where it shows | What would settle it |
|---|---|---|
| G1. Transfer links between BAAs (TSR pairs and their scheduling limits) are published per interval, not as a catalogue | `Market.links` is empty; `rules.interchange.transfer_links` is a stub | a reader of `ENE_EIM_TRANSFER_LIMITS[_TIE]` and the EDAM transfer reports |
| G2. Membership of each GHG regulation area (which BAAs or nodes) | `rules.ghg.allocation_rows` is a stub | Tariff 29.32 and 33.32 with the Appendix A definition of a GHG Regulation Area |
| G3. EDAM RSE penalty table and integer policy | run `edam_rse` names penalty table `edam_rse`, which has no rows; integers `relaxed` is assumed | Tariff 33.31.1 and the BPM for EDAM (V1, not read) |
| G4. Whether offline resources may provide IR, RC and FRP | `market.TRAITS` (IR and RC: yes, inferred from co-optimization with commitment; FRP: no, it is ramp from the dispatch level) | Tariff 31.3.1.5, 31.5; BPM-MO 7.1.3 |
| G5. (Closed on interface v2.) Response window of RC (H16) | RC products have `response_min=None`; the placeholder rows are gone | |
| G6. (Closed.) Day-ahead GHG data-item name (H15) | `component.oasis_item.MGHG` is `LMP_GHG_PRC`, the item name the day-ahead group file uses (a layout fact) | |
| G7. Imbalance-reserve bid floor | `rules.caps.bounds("ir")` returns no floor | Tariff 39.6.1.5 or Section 30 IR bid rules |
| G8. Requirement quantities are published data, not rules | `Requirement.quantity` holds `series:<family>...` names; `market.SERIES` lists the reports | adapters that bind each family to its OASIS report |
| G9. The eight AS Sub-Regions and the hourly condition that applies | one location set `as_sub_region` with `family=True` and `series:as_sub_region.members`; the region list comes from the data | Tariff 8.3.3 and the published AS requirements by region |
| G10. (Closed on interface v2.) Real-time regulation duration | `product.reg_*.duration_rt_min`, in `Product.duration_keys` for the FMM and RTD | |
