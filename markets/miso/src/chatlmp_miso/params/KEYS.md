# Parameter keys

Every key in `params/*.csv`, what it means, its unit, and which shared-engine feature will consume it (F-numbers: the feature legend below). Rows, citations and confidence live in the CSVs; this file does not repeat them. `tests/test_params.py` fails if a key is missing here.

## Conventions

- One row per `(key, effective_from)`. `effective_to` is empty for a current value; ranges for one key never overlap.
- `value` is a scalar. Curves are one string of `x:y` pairs joined by `;` (unit says what x and y are). Formulas and rules are short strings. Booleans are `true`/`false`.
- A value of `unconfirmed` means the parameter exists but its number is an open item; the engine must refuse or flag, never default it. The row's `note` names the open item (`open: ...`).
- Otherwise `effective_from` is the effective date of the earliest source version read (2024-09-30 for BPM-002 r25), a dated rule change, or the date of a snapshot. Earlier dates are not covered by this table.
- `Known true as of <date>` at the end of a note means `effective_from` is only the cited document's version stamp (or the day a public page was read), not the start of the rule. `tests/test_params.py` requires it on every row whose `effective_from` equals the cited version stamp, except one-day snapshots and a short, explicit list of rows whose date is a dated rule change (the ER25-579 effective date 2025-09-30, the CTS start 2017-10-03).
- This package's own modelling choices are not market facts and have no row here. An assumption stays only as a `low` row whose note says it is one.
- No row is read off one of MISO's data files (prices, constraints, node lists): every row cites a governing document, a monitor report or a deck (`tests/test_params.py`). A Readers' Guide is cited by its own title, with an empty `url` where none is recorded for it.
- `confidence`: `high` = read in a primary governing document; `medium` = primary but secondary in force, a monitor report, a stakeholder deck, a chart reading, or a single version; `low` = old, unverified or conflicting.
- Snapshot rows (a one-day range) describe a document as read on that day; they are checks, not rules.

## Feature legend

| F | Shared-engine feature |
|---|---|
| F1 | Price-component schema and decomposition (MEC, MLC, MCC; the E0 identity check) |
| F2 | Marginal losses (exogenous loss factors from published MLC; loss offset; reference definitions) |
| F3 | Areas and links |
| F4 | Reserve framework (requirement rows over product sets and location sets, step demand curves, MCP as a sum of duals) |
| F5 | Run framework (dispatch run, pricing run, caps and regime switches) |
| F6 | Soft constraints, penalty tables and relaxation |
| F7 | Fast-start pricing transforms (ELMP) |
| F8 | Multi-pass day-ahead orchestration |
| F9 | Multi-interval look-ahead (MISO has none in dispatch) |
| F10 | Aggregate and interface pricing (hubs, load zones, interfaces) |
| F11 | External areas (loop flow, proxy and interface rules) |
| F12 | Masked, unlocated supply back-cast |
| F15 | Mitigation interface |
| F16 | Timeline and settlement |
| F17 | Coordination with neighbouring markets (CTS, market-to-market flowgates) |
| F18 | Versioned rule parameters (every key here) |
| F19 | Data access and terms (files saved and filed by hand; offer-disclosure lags) |
| F20 | Pricing-node matching |
| F21 | Offer-curve semantics |
| F22 | Aggregate-injection rows (the RDT sub-regional constraint) |


## access.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `data.masked_offers.location_available` | Only the region is published with a masked offer. | text | 1 | F12 |
| `data.masked_offers.start_up_no_load_ramp_published` | Start-up, no-load and ramp data are not published. | bool | 1 | F12 |
| `data.masked_offers.unit_code_persistence` | Unit codes are stable only within a randomization version. | text | 1 | F12 |
| `data.offer_posting_delay_months` | Disclosure lag of cleared offers and bids; store as a rule. | months | 1 | F12, F19 |
| `terms.miso.automated_access_allowed` | MISO's site terms forbid automated access. | bool | 1 | F19 |
| `terms.miso.market_data_exception` | Whether the terms carve out market data (none found). | text | 1 | F19 |
| `terms.miso.redistribution_allowed` | MISO's site terms forbid redistribution and derivative works. | bool | 1 | F19 |

## aggregates.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `hub.arr_zone.weight_rule` | ARR-zone 'hubs' weight like load zones. | text | 1 | F10 |
| `hub.trading.weight_rule` | Trading hub weights: equal across the hub's EPNodes from 2025-03-31 (BPM-010 r21); `fixed` (BPM-002 wording) before. | text | 2 | F10 |
| `interface.mheb_rule` | Manitoba interface weighting rule. | text | 1 | F10, F11 |
| `interface.non_modeled_ba_rule` | Proxy rule for balancing authorities outside the network model. | text | 1 | F10, F11 |
| `interface.pjm.common_interface_weight_each` | Equal weight per common-interface bus (assumed). | fraction | 1 | F10, F17 |
| `interface.pjm.definition` | PJM interface definition: common interface of ten generator locations. | text | 1 | F10, F17 |
| `interface.price_rule` | Default external interface price rule. | text | 1 | F10, F11 |
| `load_zone.weight_basis` | Load zone weights: average of 24 hourly state-estimator loads. | text | 1 | F10 |
| `load_zone.weight_lag_days` | Lag of the weight set against the operating day (OD-7). | days | 1 | F10, F16 |

## caps.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `contingency_reserve_offer.cap` | Highest Spinning/Contingency Reserve offer. Also part of the ORDC floors. | USD/MW | 1 | F4, F12 |
| `edr_offer.cap` | Offer cap for Emergency Demand Response, fixed since the VOLL reform. | USD/MWh | 1 | F7, F21 |
| `energy_offer.floor` | Lowest energy offer price for generation. | USD/MWh | 1 | F21 |
| `energy_offer.hard_cap` | Highest price a verified cost-based energy offer can have; also caps emergency floors and virtual supply offers. | USD/MWh | 1 | F21, F5 |
| `energy_offer.soft_cap` | Offer price above which the IMM must verify the cost before the offer can set price. | USD/MWh | 1 | F21, F12 |
| `price_sensitive_bid.price_max` | Highest price on a DA price-sensitive demand bid; the old $2,000 cap was removed on 2025-09-30. | USD/MWh | 2 | F21, F8 |
| `regulating_reserve_offer.cap` | Highest Regulating Reserve capacity offer. | USD/MW | 1 | F4, F12 |
| `str_offline_offer.cap` | Highest offer for off-line Short-Term Reserve; online STR takes no offer. | USD/MW | 1 | F4, F12 |
| `supplemental_reserve_offer.cap` | Highest Supplemental Reserve offer. | USD/MW | 1 | F4, F12 |
| `virtual_bid.price_min` | Lowest price on a virtual supply offer or demand bid. | USD/MWh | 1 | F21, F8 |
| `virtual_demand_bid.price_max` | Highest price on a virtual demand bid; the old $2,000 cap was removed on 2025-09-30. | USD/MWh | 2 | F21, F8 |
| `virtual_supply_offer.price_max` | Highest price on a virtual supply offer. | USD/MWh | 1 | F21, F8 |

## demand_curves.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `down_ramp.demand_curve.price` | Down Ramp curve price; zero effectively disables the product. | USD/MWh | 1 | F4 |
| `ordc.legacy.low_cutoff_fraction` | Below this fraction of requirement the old ORDC price was VOLL minus the regulating curve price. | fraction_of_requirement | 1 | F4 |
| `ordc.legacy.min_price_lolp_region` | Minimum price (ORMSP) of the old LOLP-based region, 4% to 89% of requirement. | USD/MWh | 1 | F4 |
| `ordc.legacy.step1100_floor_fraction` | Lower edge of the old $1,100 step (the most severe single contingency share). | fraction_of_requirement | 1 | F4 |
| `ordc.legacy.step1100_price` | Old $1,100 ORDC step (soft cap + contingency cap); the top step of the old curve, running to the requirement. | USD/MWh | 1 | F4 |
| `ordc.market_wide.curve` | Market-wide ORDC, price at each cleared fraction of the Operating Reserve requirement ('fraction:price;...'). From 2025-09-30. | fraction_of_requirement:USD/MWh | 1 | F4 |
| `ramp_deliverability.demand_curve.price` | Violation price for the ramp post-deployment (reserve-zone) constraints. | USD/MWh | 1 | F4, F6 |
| `regulating.demand_curve.monthly_price` | MISO's monthly posted peaker proxy price for the regulating curve; `unconfirmed` (MISO's posted data, not shipped). | USD/MWh | 1 | F4 |
| `regulating.demand_curve.price_floor` | Regulating demand curve price: max(this, Monthly Average Peaker Proxy Price). | USD/MWh | 1 | F4 |
| `regulating_spinning.demand_curve.lower_step_price` | Reg+Spin curve price below 90% of requirement. | USD/MWh | 1 | F4 |
| `regulating_spinning.demand_curve.step_break_fraction` | Fraction of requirement separating the two Reg+Spin steps. | fraction_of_requirement | 1 | F4 |
| `regulating_spinning.demand_curve.upper_step_price` | Reg+Spin curve price between 90% and 100% of requirement. | USD/MWh | 1 | F4 |
| `str.demand_curve.example_3000mw` | Example STR curve for a 3,000 MW requirement ('MW:price;...'); scaling unknown. | MW_cleared:USD/MWh | 1 | F4 |
| `str.demand_curve.market_wide_cap` | Top step of the market-wide STR curve from 2022-11-29. | USD/MWh | 1 | F4 |
| `str.demand_curve.original_market_wide_price` | Market-wide STR penalty price from the 2021-12-07 launch until 2022-11-28. | USD/MWh | 1 | F4 |
| `str.post_deployment.original_price` | Sub-regional and local STR penalty price in the same window (Schedule 28C). | USD/MWh | 1 | F4, F6 |
| `up_ramp.demand_curve.curve` | Multi-step Up Ramp demand curve ('fraction:price;...'), read from a chart. | fraction_of_requirement:USD/MWh | 1 | F4 |
| `up_ramp.demand_curve.first_step_price` | Up Ramp price near the requirement; the BPM text calls this the whole curve. | USD/MWh | 1 | F4 |
| `up_ramp.demand_curve.max_price` | Top step of the Up Ramp curve. | USD/MWh | 1 | F4 |

## fast_start.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `elmp.available` | ELMP pricing pass in service (from 2015-03-01). | bool | 1 | F7, F5 |
| `elmp.emergency_pricing.available` | Emergency pricing with Proxy Offers in service. | bool | 1 | F7 |
| `elmp.phase3_da_committed_fast_start` | ELMP Phase III: DA-committed fast-start resources (low confidence). | bool | 1 | F7 |
| `elmp.settlement_price` | Which price settles: ex-post (ELMP), not ex-ante. | text | 1 | F5, F1, F16 |
| `fast_start.emergency_operations.max_notify_minutes` | Start time limit for Emergency Operations Resources. | minutes | 1 | F7 |
| `fast_start.max_min_run_hours` | Longest minimum run time a Fast Start Resource may have. | hours | 1 | F7 |
| `fast_start.offline.gsf_threshold` | Shift-factor magnitude at which an offline unit counts as relieving a constraint. | fraction | 1 | F7 |
| `fast_start.offline.max_notify_minutes` | Start time an offline unit needs to enter RT SCED-Pricing (moot while suspended). | minutes | 1 | F7 |
| `fast_start.offline.price_setting` | Whether offline fast-start units may set price (true until 2021-10-29, then suspended; open item 4 in `docs/sources.md`). | bool | 2 | F7 |
| `fast_start.online.max_notify_minutes` | Longest notification-to-injection time for an online Fast Start Resource (10 then 60 minutes). | minutes | 2 | F7 |
| `fast_start.rt_offline_allocation_intervals` | Number of RT intervals over which offline commitment cost is allocated. | dispatch_intervals | 1 | F7 |
| `fast_start.startup_allocation_hours` | Rule for spreading start-up cost over the minimum run time in the pricing pass. | formula | 1 | F7 |

## interchange.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `cts.bid_lead_minutes` | CTS bid deadline before the interval. | minutes | 1 | F17 |
| `cts.bid_pairs_max` | Maximum price/MW pairs in a CTS bid. | count | 1 | F17 |
| `cts.common_clearing_lead_minutes` | Common-clearing time before the interval. | minutes | 1 | F17 |
| `cts.interval_minutes` | CTS scheduling interval. | minutes | 1 | F17 |
| `cts.pjm.available` | PJM-MISO Coordinated Transaction Scheduling in service (from 2017-10-03). | bool | 1 | F17 |
| `cts.settlement_price` | CTS settles at actual RT LMPs. | text | 1 | F17, F16 |
| `external.loop_flow_modeled` | Loop-flow injections and withdrawals are modeled at buses. | bool | 1 | F11 |
| `rdt.default_derate_fraction_max` | High end of the default RDT derate. | fraction_of_limit | 1 | F22 |
| `rdt.default_derate_fraction_min` | Low end of MISO's default derate of the modeled RDT limit. | fraction_of_limit | 1 | F22 |
| `rdt.limit.north_to_south` | RDT contract limit, Midwest to South. | MW | 1 | F22, F3 |
| `rdt.limit.south_to_north` | RDT contract limit, South to Midwest. | MW | 1 | F22, F3 |
| `rdt.modeled_as` | The RDT is a sub-regional power balance (aggregate-injection) row. | text | 1 | F22 |
| `rdt.published_constraint_names` | Names of the RDT constraints in the binding reports. | text | 1 | F22, F14 |
| `rdt.restore_minutes` | Time allowed to return inside the RDT limits after a contingency. | minutes | 1 | F22 |

## losses.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `lmp.identity` | LMP = MEC + MLC + MCC at every node. | formula | 1 | F1 |
| `lmp.mcc_terms` | What goes into MCC, including reserve-procurement and RDT duals. | formula | 1 | F1, F4, F22 |
| `lmp.mec_formula` | MEC as the fixed-demand-weighted average LMP. | formula | 1 | F1, F2 |
| `lmp.mlc_formula` | MLC = -MLSF x MEC; invert to get loss factors from published prices. | formula | 1 | F2, F14 |
| `lmp.reference_bus.da` | Reference bus definition in the DA market. | text | 1 | F2, F10 |
| `lmp.reference_bus.rt` | Reference bus definition in the RT market. | text | 1 | F2, F10 |
| `loss.da_modeled_losses` | DA SCED loss constraint with loss offset. | formula | 1 | F2 |
| `loss.rt_loss_offset_factor` | RT loss offset factor (negative). | formula | 1 | F2 |
| `loss.rt_system_loss_rate` | RT system loss rate from the state estimator. | formula | 1 | F2 |
| `loss.scuc_penalty_factor` | SCUC marginal-loss penalty factor. | formula | 1 | F2, F8 |

## mitigation.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `mitigation.bca.energy_conduct_pct` | BCA energy conduct test, percent over reference level. | ratio_over_reference | 1 | F15 |
| `mitigation.bca.energy_conduct_usd` | BCA energy conduct test, dollars over reference level. | USD/MWh | 1 | F15 |
| `mitigation.bca.energy_exempt_below` | Offers below this price are never withholding. | USD/MWh | 1 | F15 |
| `mitigation.bca.impact_pct` | BCA price impact test, percent. | ratio_over_reference | 1 | F15 |
| `mitigation.bca.impact_usd` | BCA price impact test, dollars. | USD/MWh | 1 | F15 |
| `mitigation.bca.start_up_conduct_pct` | BCA start-up offer conduct test. | ratio_over_reference | 1 | F15 |
| `mitigation.cgsfc.default` | Default shift-factor cutoff for BCA membership. | fraction | 1 | F15 |
| `mitigation.cgsfc.ge_345kv` | Cutoff for 345 kV and above. | fraction | 1 | F15 |
| `mitigation.cgsfc.gt_138_lt_345kv` | Cutoff for 138-345 kV facilities. | fraction | 1 | F15 |
| `mitigation.dnca.impact_usd` | Dynamic Narrow Constrained Area impact threshold. | USD/MWh | 1 | F15 |
| `mitigation.nca.binding_hours_threshold` | Expected binding hours that make an area a Narrow Constrained Area. | hours_per_year | 1 | F15 |
| `mitigation.nca.constrained_hours_cap` | Cap on constrained hours in the NCA threshold. | hours | 1 | F15 |

## offers.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `offer.curve_flag` | Slope or block flag on each offer. | text | 1 | F21, F12 |
| `offer.energy_pairs_max` | Maximum MW/price pairs per hourly energy offer. | count | 1 | F21 |
| `offer.sced_linearization_max_steps` | Maximum steps per curve in the DA SCED linearization. | count | 1 | F21 |
| `offer.sced_linearization_step` | Price step of the DA SCED offer linearization. | USD/MWh | 1 | F21 |
| `offer.scuc_linearization` | SCUC uses coarser average-price steps. | text | 1 | F21 |
| `offer.virtual_blocks_max` | Maximum blocks on bids and virtuals. | count | 1 | F21 |

## penalties.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `relaxation.da_transmission` | Whether transmission relaxation is automatic in the DA SCED (manual). | text | 1 | F6, F8 |
| `relaxation.over_relax_fraction` | Extra relaxation beyond the violation before re-solving SCED. | fraction_of_violation | 1 | F6 |
| `sced.da_runs_per_hour` | Number of DA SCED executions per hour (two, with AC contingency deltas in between). | count | 1 | F8, F5 |
| `tcdc.applies_to_m2m` | Whether Schedule 28A curves apply to M2M constraints (they do not). | bool | 1 | F6, F17 |
| `tcdc.group1.ge_102pct.100_161kv` | Group 1 transmission constraint demand curve price at or above 102% of the limit, above 100 kV and below 161 kV; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.ge_102pct.ge_161kv` | Group 1 transmission constraint demand curve price at or above 102% of the limit, 161 kV and above; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.ge_102pct.irol` | Group 1 transmission constraint demand curve price at or above 102% of the limit, IROL; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.ge_102pct.le_100kv` | Group 1 transmission constraint demand curve price at or above 102% of the limit, 100 kV and below; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.gt_100_lt_102pct.100_161kv` | Group 1 transmission constraint demand curve price above 100% and below 102%, above 100 kV and below 161 kV; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.gt_100_lt_102pct.ge_161kv` | Group 1 transmission constraint demand curve price above 100% and below 102%, 161 kV and above; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.gt_100_lt_102pct.irol` | Group 1 transmission constraint demand curve price above 100% and below 102%, IROL; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group1.gt_100_lt_102pct.le_100kv` | Group 1 transmission constraint demand curve price above 100% and below 102%, 100 kV and below; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.ge_102pct.100_161kv` | Group 2 transmission constraint demand curve price at or above 102% of the limit, above 100 kV and below 161 kV; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.ge_102pct.ge_161kv` | Group 2 transmission constraint demand curve price at or above 102% of the limit, 161 kV and above; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.ge_102pct.le_100kv` | Group 2 transmission constraint demand curve price at or above 102% of the limit, 100 kV and below; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.gt_100_lt_102pct.100_161kv` | Group 2 transmission constraint demand curve price above 100% and below 102%, above 100 kV and below 161 kV; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.gt_100_lt_102pct.ge_161kv` | Group 2 transmission constraint demand curve price above 100% and below 102%, 161 kV and above; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.group2.gt_100_lt_102pct.le_100kv` | Group 2 transmission constraint demand curve price above 100% and below 102%, 100 kV and below; 2015 vintage, low confidence. | USD/MWh | 1 | F6 |
| `tcdc.notice_of_temporary_change` | Notice rule for temporary changes to penalty factors (Schedule 28A section 3.3). | text | 1 | F6 |
| `tcdc.override.observed_top_step` | Operator-raised top TCDC step seen in the 2025-09-16 South emergency. | USD/MWh | 1 | F6 |
| `tcdc.rdt.step1_price` | RDT demand curve price at the limit (Schedule 28B). | USD/MWh | 1 | F6, F22 |
| `tcdc.rdt.step2_price` | RDT demand curve price from the second step. | USD/MWh | 1 | F6, F22 |
| `tcdc.rdt.step2_start_fraction` | Fraction of the modeled RDT limit where the second step starts. | fraction_of_limit | 1 | F6, F22 |
| `tcdc.rpe.price` | Reserve Procurement Enhancement constraint demand value. | USD/MWh | 1 | F6, F4 |
| `tcdc.step2_start_fraction` | Fraction of the limit where the second Schedule 28A step starts (2015 vintage). | fraction_of_limit | 1 | F6 |
| `tcdc.tlr.ge_10mw_over` | TLR constraint price when 10 MW or more over the limit (2015 vintage). | USD/MW | 1 | F6 |
| `tcdc.tlr.gt_0_lt_10mw_over` | TLR constraint price when under 10 MW over the limit (2015 vintage). | USD/MW | 1 | F6 |
| `tcdc.tlr.step2_start_mw` | MW over the limit where the second TLR step starts (2015 vintage). | MW_over_limit | 1 | F6 |

## reserves.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `down_ramp.deploy_window_minutes_da` | Down Ramp deploy window scaled for DA and forward runs. | minutes | 1 | F4 |
| `down_ramp.deploy_window_minutes_rt` | Down Ramp deploy window in real time. | minutes | 1 | F4 |
| `reserve.contingency.deploy_minutes` | Contingency Reserve Deployment Period: Spinning and Supplemental response time. | minutes | 1 | F4 |
| `reserve.contingency.max_resource_fraction` | Most of the Contingency Reserve requirement one resource may clear. | fraction_of_requirement | 1 | F4 |
| `reserve.contingency.min_requirement` | Floor on the market-wide Contingency Reserve requirement. | text | 1 | F4 |
| `reserve.cr_restoration_minutes` | Contingency Reserve restoration period after a disturbance. | minutes | 1 | F4 |
| `reserve.hierarchy` | Substitution order of the operating reserves; higher-quality reserve satisfies lower-quality requirements. | text | 1 | F4 |
| `reserve.mcp.down_ramp` | Clearing price of down ramp as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.reg` | Clearing price of reg as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.spin_demand` | Clearing price of spin demand as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.spin_gen` | Clearing price of spin gen as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.str` | Clearing price of str as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.supp_demand` | Clearing price of supp demand as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.supp_gen` | Clearing price of supp gen as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.mcp.up_ramp` | Clearing price of up ramp as a sum of constraint duals (market and zonal forms). | dual_sum | 1 | F4, F1 |
| `reserve.regulating.deployment_factor_multiplier` | Multiplier converting mean deployed mileage per interval into deployments per hour for the regulation total offer. | intervals_per_hour | 1 | F4, F21 |
| `reserve.regulating.max_resource_fraction` | Most of the Regulating requirement one resource may clear. | fraction_of_requirement | 1 | F4 |
| `reserve.regulating.requirement_mw` | Hourly market-wide Regulating requirement range (as-of snapshots). | MW_hourly_range | 2 | F4, F12 |
| `reserve.regulating.response_minutes` | Regulation Response Time: cleared regulation is deployable up and down within it. | minutes | 1 | F4 |
| `reserve.spinning.requirement_mw` | Hourly market-wide Spinning requirement (as-of snapshots). | MW_hourly | 2 | F4, F12 |
| `reserve.supplemental.requirement_mw` | Market-wide Supplemental requirement. | MW | 1 | F4, F12 |
| `reserve.zone.count` | Number of reserve zones; unconfirmed. | count | 1 | F4, F20 |
| `reserve.zone.reconfiguration` | How often reserve zones are re-drawn. | text | 1 | F4, F20 |
| `str.deploy_minutes` | Short-Term Reserve response time; product live from 2021-12-07. | minutes | 1 | F4 |
| `str.max_resource_fraction` | Most of the STR requirement one resource may clear. | fraction_of_requirement | 1 | F4 |
| `str.requirement.min_mw` | Lower bound on the market-wide STR requirement. | MW | 1 | F4, F12 |
| `str.requirement.normal_range_mw` | Normal hourly STR requirement range for one season. | MW_hourly_range | 1 | F4, F12 |
| `up_ramp.deploy_window_minutes_da` | Up Ramp deploy window scaled for DA and forward runs. | minutes | 1 | F4 |
| `up_ramp.deploy_window_minutes_rt` | Up Ramp deploy window in real time. | minutes | 1 | F4 |
| `up_ramp.requirement.forecast_ramp_floor_mw` | Floor on the forecast 10-minute net-load ramp part of the Up Ramp requirement. | MW | 1 | F4 |
| `up_ramp.requirement.uncertainty_mw` | Net-load uncertainty part of the Up Ramp requirement. | MW | 2 | F4 |

## settlement.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `settlement.da.interval_minutes` | DA settlement interval. | minutes | 1 | F16 |
| `settlement.load_zone_price_lag_days` | Load-zone weight lag used in settlement. | days | 1 | F16, F10 |
| `settlement.make_whole.products` | Make-whole payments outside price formation. | text | 1 | F16 |
| `settlement.rt.interval_minutes` | RT settlement interval. | minutes | 1 | F16 |
| `settlement.rt.interval_weight` | Weight of one RT interval in hourly roll-ups. | hour_fraction | 1 | F16 |
| `settlement.virtual.forced_off_asset_adjustment` | Extra settlement for virtuals at forced-off-asset nodes. | formula | 1 | F16 |
| `settlement.virtual.rt_leg` | How virtual positions unwind in real time (hourly RT LMP). | text | 1 | F16, F8 |

## shortage.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `emergency_offer_floor.tier1_max` | Cap on the Tier I floor. | USD/MWh | 1 | F7, F5 |
| `emergency_offer_floor.tier1_min` | Minimum of the Tier I Emergency Offer Floor (floor = highest economic offer, at least this). | USD/MWh | 1 | F7, F5 |
| `emergency_offer_floor.tier2_max` | Cap on the Tier II floor. | USD/MWh | 1 | F7, F5 |
| `emergency_offer_floor.tier2_min` | Minimum of the Tier II Emergency Offer Floor. | USD/MWh | 1 | F7, F5 |
| `ordc.cap` | Upper limit of the ORDC. | USD/MWh | 1 | F4 |
| `ordc.floor_below_mssc` | ORDC floor once cleared Operating Reserve is below the most severe single contingency. | USD/MWh | 1 | F4 |
| `ordc.floor_economic` | ORDC value for shortages above the most severe single contingency share. | USD/MWh | 1 | F4 |
| `price.scale_factor.fixed_demand_max` | Upper bound on the Fixed Demand Scale Factor: a deficit spreads equally over fixed demand and exports, and every LMP and MCP goes to VOLL. | ratio | 1 | F6, F1 |
| `voll.circuit_breaker.da_close_pricing_voll` | DA and RT Pricing VOLL for the next operating day if the shortage persists at the 10:30 EPT DA close. | USD/MWh | 1 | F5 |
| `voll.circuit_breaker.extended_pricing_voll` | Pricing VOLL after each further DA close in the same emergency. | USD/MWh | 1 | F5 |
| `voll.circuit_breaker.rt_pricing_voll` | Real-time Pricing VOLL after the first circuit breaker. | USD/MWh | 1 | F5 |
| `voll.circuit_breaker.rt_trigger_hours` | Hours of real-time EEA-3 load shedding before the real-time Pricing VOLL drops. | hours | 1 | F5 |
| `voll.pricing` | Pricing VOLL: cap on every LMP and MCP and the administrative price in EEA-3. Switches on 2025-09-30. | USD/MWh | 2 | F5, F6 |
| `voll.system` | System VOLL: scales the loss-of-load-probability curve in the ORDC (35,000 from 2025-09-30; one VOLL before). | USD/MWh | 2 | F4, F5 |

## timeline.csv

| Key | Meaning | Unit | Rows | Feature |
|---|---|---|---|---|
| `da.close` | DA market close. | hh:mm EPT on OD-1 | 1 | F16, F8 |
| `da.engine_sequence` | Order of the DA engines; prices come from the last pricing pass. | text | 1 | F8, F5 |
| `da.rac_rebid_end` | End of the post-DA RAC re-offer window. | hh:mm EPT on OD-1 | 1 | F16 |
| `da.rac_rebid_start` | Start of the post-DA RAC re-offer window. | hh:mm EPT on OD-1 | 1 | F16 |
| `da.results_ex_ante_posted` | DA awards and ex-ante prices posted. | hh:mm EPT on OD-1 | 1 | F16 |
| `da.results_ex_post_posted_by` | DA ex-post prices posted by. | hh:mm EPT on OD-1 | 1 | F16 |
| `lac.horizon` | Look-Ahead Commitment horizon (commitment only). | text | 1 | F8, F9 |
| `rac.next_day_analysis_end` | End of the next-day RAC analysis; commitments then notified. | hh:mm EPT on OD-1 | 1 | F16, F8 |
| `rt.close_before_hour_minutes` | RT market closes this long before an operating hour. | minutes | 1 | F16 |
| `rt.dispatch_interval_minutes` | RT dispatch interval (single-interval SCED). | minutes | 1 | F16, F9 |
| `rt.market_open` | Real-time market opens for the operating day. | hh:mm EST on OD-1 | 1 | F16 |
| `rt.sced_start_before_interval_end_seconds` | SCED start offset before the interval end. | seconds | 1 | F16 |
| `rt.setpoint_interval_seconds` | Set-point instruction cadence. | seconds | 1 | F16 |
| `time.base` | Time base of every published hour: hour-ending EST, no DST. | text | 1 | F16 |

## Gaps found by the Market definition

What `market.py` and `rules/` need that these tables do not hold. Each is a refusal or a flag in code, never a default. References that are not parameters use `series:<name>` (a published series, `market.SERIES`) or `registry:<name>` (a node-registry table, `market.REGISTRIES`).

- **No rule before 2024-09-30.** Most rule rows start with BPM-002 r25, so `market.build()` refuses earlier days (`time.base` has no row). Back-casts of 2023-01-01 to 2024-09-29 need BPM-002 r23/r24 rows.
- **Hourly reserve requirements.** `reserve.regulating.requirement_mw`, `reserve.spinning.requirement_mw`, `str.requirement.normal_range_mw` are ranges or snapshots. The hourly quantities are `series:` references whose source file is not yet identified.
- **Down Ramp requirement.** No quantity in any source read; its curve price `down_ramp.demand_curve.price` disables the product.
- **Schedule 28C after 2022-11-28.** Only `str.post_deployment.original_price` (to 2022-11-28) is held: the STR post-deployment curve refuses on later days.
- **STR curve scaling.** `str.demand_curve.example_3000mw` is one example; the rule that scales it with the requirement is open.
- **Pre-reform shortage values before 2025-04-04.** `voll.pricing`, `voll.system`, `ordc.legacy.min_price_lolp_region`, `ordc.legacy.step1100_price` and `price_sensitive_bid.price_max` (the values ER25-579 replaced on 2025-09-30) are cited to that order, so their rows start on its issue date, 2025-04-04, though the values are older; reading them on an earlier day refuses. Rows from an earlier cited document would open 2024-09-30 to 2025-04-03.
- **Legacy ORDC shape.** Before 2025-09-30 the LOLP region between `ordc.legacy.low_cutoff_fraction` and `ordc.legacy.step1100_floor_fraction` is known only by its minimum price, and the $1,100 step's top edge (the requirement) is inferred because the $200 step in BPM-002 r25 was removed in December 2021; the curve carries open notes for both.
- **Monthly regulating price.** `regulating.demand_curve.monthly_price` is `unconfirmed`: the monthly figures are MISO's posted data, so none ships, and reading the key raises `Unresolved`. `schedules.regulating` catches it and shows the floor as a flagged lower bound (`Curve.open`) for every month.
- **Membership and names.** Hub, load-zone, ARR-zone, interface, reserve-zone and region membership, and the hub and interface names themselves, are registries a person supplies (`<archive>/nodes/`), not parameters: the package ships none.
- **Already open here:** current Schedule 28A steps (`tcdc.*`, 2015 vintage), `reserve.zone.count`, `interface.pjm.common_interface_weight_each`.
