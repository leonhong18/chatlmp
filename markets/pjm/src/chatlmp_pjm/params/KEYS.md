# Parameter keys

Every key in `params/*.csv`, what it means, its unit, and which shared-engine feature will read it. The features are numbered F1-F22:

- F1 price components and decomposition; F2 marginal losses; F3 areas and links; F4 reserve framework; F5 run framework (dispatch and pricing runs); F6 soft constraints and penalty tables; F7 fast-start pricing; F8 day-ahead pass orchestration; F9 multi-interval look-ahead; F10 aggregate and interface pricing; F11 external areas; F12 masked-supply back-cast; F13 fundamental supply stack; F14 network-at-the-point inference; F15 mitigation interface; F16 timeline and settlement; F17 coordination with neighbouring markets (CTS, market-to-market); F18 versioned parameters; F19 data access and terms; F20 pricing-node matching; F21 offer-curve semantics; F22 aggregate-injection rows.

How to read a row: a key can have several rows with different `effective_from` dates; look up the row whose range contains the interval being priced. A key with one row whose `effective_from` is a document date means the true start of the rule was not established (the note says so); do not apply it to earlier history without checking. Confidence `low` always names the open item in `note`. Values for pending (not in force) rules are keyed `pending_*` and must not be used in back-casts.

The test suite requires every key in the CSVs to appear below, and every row below to match at least one key.


## Offer caps and price-setting limits (`params/caps.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `offer.energy_market_based_cap` | Highest market-based (price-based) energy offer a generator may submit | USD/MWh | F21, F15 |
| `offer.cost_based_price_setting_limit` | Highest verified cost-based offer that can set LMP; above it the unit is dispatched but price-capped here | USD/MWh | F1, F21 |
| `offer.market_offer_cap_when_cost_above_price_setting_limit` | Market-based offer ceiling when the cost-based offer exceeds the price-setting limit | USD/MWh | F21 |
| `offer.cost_based_screen_threshold` | Cost-based segments above this are screened before they can be used in dispatch or LMP | USD/MWh | F21, F15 |
| `offer.fast_start_composite_screen_threshold` | Composite offers above this are screened component by component | USD/MWh | F7 |
| `offer.fast_start_composite_cap` | Composite offer ceiling; start-up then no-load are adjusted down above it | USD/MWh | F7 |
| `offer.demand_reduction_cap` | Demand-reduction offer cap (market-based) | USD/MWh | F21 |
| `offer.demand_reduction_cap_verified_cost` | Demand-reduction cap when cost-verified | USD/MWh | F21 |
| `offer.virtual_and_nongen_cap` | Cap on increments, decrements, exports and other non-generator energy bids/offers | USD/MWh | F8, F21 |
| `offer.price_sensitive_demand_cap_base` | Base of the price-sensitive demand bid cap (plus step-1 primary and synchronized penalties) | USD/MWh | F8, F21 |
| `offer.price_sensitive_demand_cap_max` | Hard ceiling on a price-sensitive demand bid | USD/MWh | F8, F21 |
| `offer.utc_spread_limit_abs` | Up-to-congestion bids must lie within plus or minus this spread | USD/MWh | F8, F21 |
| `offer.energy_floor` | Lowest energy offer; 'none_found' means no explicit floor located (open) | text | F21, F1 |
| `offer.reserve_offer_floor` | Reserve offers cannot be negative | USD/MWh | F4, F21 |
| `offer.pumped_storage_energy_offer_cap_note` | Pointer to a separate pumped-storage energy offer rule in OA Sch.1 1.10.1A(d)(xi); not transcribed | text | F21 |

## Offer structure and bid screening (`params/offers.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `offer.price_points_max` | Price/MW points per offer curve that the masked offer feed's layout carries (a feed layout; no rule states a maximum) | count | F21, F12 |
| `offer.use_offer_slope_default` | Default of the per-offer slope switch: 0 stepped, 1 sloped | flag | F21, F12 |
| `offer.ramp_rate_default` | Default ramp rate when none submitted | MW/min | F21 |
| `offer.startup_noload_default` | Default start-up and no-load costs | USD | F21, F7 |
| `offer.schedules_per_resource` | Which schedules a resource carries (cost-based, price-based, parameter-limited) | text | F15, F21 |
| `offer.storage_hybrid_da_participation` | Storage and hybrids may only self-schedule in the day-ahead market | text | F8, F21 |
| `offer.revision_lead_before_operating_hour` | Offers can be revised until this long before the operating hour | minutes | F16, F8 |
| `offer.demand_bid_limit_multiplier` | LSE demand bid screening multiplier on the zonal peak reference | ratio | F8 |
| `offer.demand_bid_limit_adder` | LSE demand bid screening floor increment over the reference | MW | F8 |

## Reserve requirements, locations, products and cascade (`params/reserves.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `reserve.sync_reliability_multiplier` | Synchronized reliability requirement as a multiple of the most severe single contingency (dated adder) | ratio_of_MSSC | F4 |
| `reserve.primary_multiplier_of_sync_reliability` | Primary reliability requirement as a multiple of the synchronized reliability requirement | ratio | F4 |
| `reserve.thirty_minute_floor` | Floor in the 30-minute reliability requirement max(primary, gas contingency, floor) | MW | F4 |
| `reserve.thirty_minute_includes_gas_contingency` | The 30-minute requirement includes the largest active gas contingency | flag | F4 |
| `reserve.extended_requirement_increment` | MW added to a requirement to form the extended (step-2) requirement | MW | F4 |
| `reserve.largest_single_contingency_basis_da` | How the day-ahead largest single contingency is chosen | text | F4 |
| `reserve.largest_single_contingency_basis_rt` | How the real-time largest single contingency is chosen | text | F4 |
| `reserve.active_reserve_group_threshold` | Station capacity above which a multi-unit station is one contingency | MW | F4 |
| `reserve.rto_zone_count` | Number of always-modelled RTO reserve zones | count | F4 |
| `reserve.active_subzones_max` | Reserve sub-zones active at one time; sub-zone MW count toward the RTO | count | F4 |
| `reserve.subzone_30min_default` | 30-minute sub-zone is not modelled by default | text | F4 |
| `reserve.subzone_list_update` | When sub-zone bus lists are republished | text | F4, F18 |
| `reserve.requirement_extension_trigger` | Conditions under which requirements are extended | text | F4 |
| `reserve.sync_response_time` | Response time of synchronized and non-synchronized (primary) reserve | minutes | F4 |
| `reserve.secondary_response_time` | Response time of secondary reserve | minutes | F4 |
| `reserve.cascade_synchronized_counts_toward` | Requirement rows synchronized reserve also counts toward | text | F4 |
| `reserve.cascade_nonsynchronized_counts_toward` | Requirement rows non-synchronized reserve counts toward | text | F4 |
| `reserve.cascade_secondary_counts_toward` | Requirement rows secondary reserve counts toward | text | F4 |
| `reserve.srmcp_formula` | Synchronized reserve price as a sum of requirement shadow prices | text | F4 |
| `reserve.nsrmcp_formula` | Non-synchronized reserve price as a sum of requirement shadow prices | text | F4 |
| `reserve.secrmcp_formula` | Secondary reserve price as a sum of requirement shadow prices | text | F4 |
| `reserve.da_clearing_prices_from` | Which run supplies day-ahead reserve prices | text | F5 |
| `reserve.rt_flexible_reserve_commit` | Real-time SCED commits flexible reserves every run | text | F4, F9 |
| `reserve.secondary_offer_price` | Offer price used for secondary reserve (opportunity cost) | USD/MWh | F4 |
| `reserve.ancillary_ramp_product` | No separate ramp or uncertainty product today | text | F4 |
| `regulation.rt_commitment` | Regulation is committed half-hourly by ASO and honoured by RT SCED | text | F4, F5 |
| `model_file.reserve_subzone_buses` | Pointer to the posted sub-zone bus list: membership of the reserve sub-zone location set | text | F4, F18 |

## Reserve demand curves, price caps and shortage pricing (`params/demand_curves.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `reserve_curve.step1_penalty_factor` | Price of the first demand-curve step, up to the reliability requirement | USD/MWh | F4, F6 |
| `reserve_curve.step2_penalty_factor` | Price of the second step, for the extended requirement | USD/MWh | F4, F6 |
| `reserve_curve.step2_extension_mw` | Width of the second step beyond the reliability requirement | MW | F4 |
| `reserve_price_cap.synchronized` | Cap on the synchronized reserve clearing price | USD/MWh | F4, F1 |
| `reserve_price_cap.synchronized_multiplier` | Synchronized price cap as a multiple of the step-1 penalty | x_step1_penalty | F4 |
| `reserve_price_cap.nonsynchronized` | Cap on the non-synchronized reserve clearing price | USD/MWh | F4, F1 |
| `reserve_price_cap.nonsynchronized_multiplier` | Non-synchronized cap as a multiple of the step-1 penalty | x_step1_penalty | F4 |
| `reserve_price_cap.secondary` | Cap on the secondary reserve clearing price | USD/MWh | F4, F1 |
| `reserve_price_cap.secondary_multiplier` | Secondary cap as a multiple of the step-1 penalty | x_step1_penalty | F4 |
| `shortage.max_energy_component` | Largest energy component of LMP in a reserve shortage | USD/MWh | F1, F6 |
| `shortage.voltage_reduction_forces_first_step` | Voltage reduction or load dump forces first-step shortage prices | flag | F4, F1 |
| `shortage.da_applies` | Shortage pricing also applies in the day-ahead market | flag | F4, F8 |
| `reserve_curve.pending_sync_single_step` | PENDING, not in force: single-step synchronized reserve price in the reserve-certainty package | USD/MWh | F4 |
| `reserve_curve.pending_da_scheduling_reserve_step` | PENDING, not in force: day-ahead scheduling reserve step | USD/MWh | F4 |

## Constraint penalty factors (dispatch run versus pricing run) (`params/penalties.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `tcpf.da_dispatch_run` | Constraint penalty factor in the day-ahead dispatch run | USD/MWh | F5, F6 |
| `tcpf.da_pricing_run` | Constraint penalty factor in the day-ahead pricing run | USD/MWh | F5, F6 |
| `tcpf.rt_internal` | Real-time constraint penalty factor for PJM-internal, non-M2M constraints | USD/MWh | F6 |
| `tcpf.rt_m2m_oa_default` | Real-time market-to-market constraint penalty per the OA (open: Manual 11 differs) | USD/MWh | F6, F17 |
| `tcpf.rt_m2m_manual11_reading` | What Manual 11 says for the same constraints (conflicts with the OA; open) | USD/MWh | F6, F17 |
| `tcpf.constraint_override_authority` | PJM may change penalty factors per constraint and must post them | text | F6 |
| `tcpf.da_dispatch_cut_to_2000_posted` | Posted day-ahead dispatch-run cuts to $2,000 for named constraints | USD/MWh | F6 |
| `tcpf.stability_limit_in_lmp` | Stability limits become generator caps whose shadow price is outside LMP | flag | F6, F1 |
| `tcpf.penalty_never_sets_marginal_value_if_controllable` | Penalty sets the marginal value only when the constraint cannot be controlled at or below it | flag | F6 |
| `tcpf.pending_joint_energy_reserve_default` | PENDING, not in force: default for joint energy-reserve constraints | USD/MWh | F6 |

## Marginal losses, reference and loss surplus (`params/losses.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `loss.marginal_losses_in_lmp` | LMP carries a marginal loss component | flag | F1, F2 |
| `loss.component_names` | The three published LMP components | text | F1 |
| `loss.method` | Loss method: EMS loss penalty factors | text | F2 |
| `loss.reference_kind` | The reference is a distributed load-weighted reference, not a bus | text | F2, F10 |
| `loss.reference_weights_rt` | Real-time reference weights | text | F2, F10 |
| `loss.reference_weights_da` | Day-ahead reference weights (firm load; price-sensitive demand and virtual load are outside them) | text | F2, F10 |
| `loss.lpc_normalisation` | How the pricing calculator distributes losses (open: zero at reference?) | text | F2 |
| `loss.price_scaling` | No scaling of the loss price found | text | F2, F1 |
| `loss.surplus_allocation` | How the marginal loss surplus is returned | text | F2 |
| `loss.deration_factor_basis` | Settlement loss de-ration factor definition (accounting only) | text | F16, F2 |
| `loss.de_energized_bus_price` | De-energized buses take the price of the nearest energized bus | text | F1 |

## Daily clock and engine cadence (`params/timeline.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `clock.da_bid_close` | Day-ahead bid window closes | EPT | F16, F8 |
| `clock.da_results_posted_by` | Day-ahead results posted by | EPT | F16, F8 |
| `clock.rt_offer_rebid_close` | Real-time offer re-bid window closes | EPT | F16 |
| `clock.rac_run_start` | Reliability Assessment and Commitment run starts | EPT | F8 |
| `clock.intraday_commitment_runs` | Intraday commitment run times | EPT | F8 |
| `clock.offer_revision_reopens` | Offer revisions reopen after the RAC run | EPT | F16 |
| `clock.da_horizon_rsc` | Hours covered by the day-ahead commitment stage | hours | F8 |
| `clock.da_stages` | Day-ahead stage chain | text | F8, F5 |
| `clock.aso_cadence` | Ancillary Services Optimizer cadence | minutes | F9, F4 |
| `clock.it_sced_horizon` | Intermediate-term SCED look-ahead | hours | F9 |
| `clock.rt_sced_target_ahead_min` | RT SCED target time ahead (low end) | minutes | F9, F16 |
| `clock.rt_sced_target_ahead_max` | RT SCED target time ahead (high end) | minutes | F9, F16 |
| `clock.rt_sced_ramp_window` | Minutes of ramp in the achievable target rule | minutes | F9 |
| `clock.lpc_interval` | Locational Pricing Calculator interval | minutes | F16, F5 |
| `clock.price_basis` | Time base of market times | tz | F16 |
| `clock.cts_clearing_interval` | Coordinated Transaction Scheduling interval | minutes | F17, F16 |
| `clock.cts_common_clearing_lead` | CTS common clearing runs this long before the interval | minutes | F17 |

## Dated design changes and go-lives (back-cast switch dates) (`params/milestones.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `milestone.marginal_losses_live` | Marginal losses enter LMP | date | F18, F2 |
| `milestone.offer_verification_order_831` | Verified cost offers up to $2,000 may set price | date | F18, F21 |
| `milestone.five_minute_settlement_live` | Five-minute real-time settlement | date | F16, F18 |
| `milestone.tcpf_defaults_effective` | Constraint penalty defaults written into the tariff | date | F18, F6 |
| `milestone.fast_start_pricing_live` | Dispatch/pricing split with fast-start integer relaxation | date | F5, F7, F18 |
| `milestone.reserve_price_formation_live` | Current reserve products and curves | date | F4, F18 |
| `milestone.sync_reserve_adder_130` | Synchronized reserve adder introduced | date | F4, F18 |
| `milestone.sync_reserve_adder_120` | Synchronized reserve adder cut | date | F4, F18 |
| `milestone.tcpf_modification_authority` | Per-constraint penalty modification authority | date | F6, F18 |
| `milestone.ngem_da_parallel_start` | New day-ahead engine parallel production starts | date | F18, F8 |
| `milestone.ngem_da_live` | New day-ahead engine in production | date | F18, F8 |
| `milestone.ngem_rt_parallel_ops` | Planned real-time engine parallel operations | text | F18, F9 |
| `milestone.regulation_phase1_live` | Regulation redesign phase 1 | date | F4, F18 |
| `milestone.regulation_phase2_go_live` | Regulation redesign phase 2 (separate up/down); two dated statements | date | F4, F18 |
| `milestone.reserve_certainty_vote` | Pending reserve-certainty package: next governance gate | date | F4, F18 |
| `milestone.pjm_miso_cts_live` | PJM-MISO coordinated transaction scheduling live | date | F17, F18 |
| `milestone.pjm_nyiso_cts_live` | PJM-NYISO coordinated transaction scheduling live | date | F17, F18 |
| `milestone.order_2222_der_aggregation` | Pending DER aggregation effective date (not a price rule) | date | F18 |

## Settlement intervals and the run that supplies prices (`params/settlement.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `settlement.da_interval` | Day-ahead settlement interval | minutes | F16 |
| `settlement.rt_interval` | Real-time settlement interval | minutes | F16 |
| `settlement.deviation_settled_by` | Where deviations are settled | text | F16, F10 |
| `settlement.price_run_for_rt` | RT prices come from the LPC pricing run | text | F5, F1 |
| `settlement.price_run_for_da` | DA prices come from the pricing run | text | F5, F1 |
| `settlement.price_verification` | Ex-post verification and recalculation of real-time prices | text | F1 |
| `settlement.real_time_price_basis_for_lmp` | Which interval an LPC price applies to | text | F16 |
| `settlement.loss_deration_unit` | Unit of the loss de-ration factor | text | F16 |

## Fast-start (extended) pricing (`params/fast_start.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `fast_start.eligible_notify_plus_startup_max` | Notification plus start-up time limit for fast-start eligibility | hours | F7 |
| `fast_start.eligible_min_run_or_min_down_max` | Minimum run (or down) time limit for fast-start eligibility | hours | F7 |
| `fast_start.integer_relaxation` | Integer relaxation applies in the pricing run only | text | F5, F7 |
| `fast_start.composite_offer_formula` | Composite offer with amortized start-up and no-load | text | F7 |
| `fast_start.startup_amortization_rounding` | Minimum run time rounded up to the nearest 1/N hour | intervals_per_hour | F7 |
| `fast_start.da_min_run_hours` | The minimum run time day-ahead composite offers amortize start-up over | hours | F7 |
| `fast_start.default_technologies` | Technologies deemed fast-start by default | text | F7 |
| `fast_start.exclusions` | Resources that are not Eligible Fast-Start Resources | text | F7 |

## Virtual products (`params/virtuals.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `virtual.types_da_only` | Virtual products exist in the day-ahead market only | text | F8 |
| `virtual.inc_dec_locations` | Where increments and decrements may be placed | text | F8, F10 |
| `virtual.utc_clears_on` | Up-to-congestion clears on the total LMP difference | text | F8, F21 |
| `virtual.utc_source_sink_list` | Source/sink pairs are a posted list | text | F8 |
| `virtual.max_segments_per_participant` | Optional per-participant virtual segment limit | count | F8 |
| `virtual.can_set_da_price` | Virtuals can set the day-ahead price | flag | F8, F1 |

## Market power mitigation (`params/mitigation.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `mitigation.test` | Local market power test | text | F15 |
| `mitigation.supply_cost_threshold` | Supply counted up to this multiple of the cost-based clearing price | x_cost_based_clearing_price | F15 |
| `mitigation.where_run` | Where the test runs | text | F15, F8 |
| `mitigation.cap_rule` | Offer cap applied to units that fail the test | text | F15 |
| `mitigation.cost_offer_adder_pct` | Percent adder on cost-based incremental cost | percent | F15 |
| `mitigation.cost_offer_adder_max` | Dollar ceiling on that adder | USD/MWh | F15 |
| `mitigation.offer_cap_persists_to_real_time` | DA offer caps carry into real time | flag | F15 |
| `mitigation.cost_policy_manual` | Pointer to the cost development manual | text | F15 |

## Pricing locations, hubs, interfaces and public model files (`params/aggregates.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `interface.annual_review_deadline` | Month-day by which interface weights are republished | MM-DD | F10, F18 |
| `interface.weight_basis` | Interface weights come from flow-impact analysis | text | F10 |
| `locations.model_update_cadence` | Network model rebuild cadence | text | F20, F18 |
| `locations.coordinates_public` | Whether coordinates are public (they are CEII) | flag | F20 |
| `model_file.bus_model` | Pointer to the public pnode directory file (not copied here) | file | F20 |
| `model_file.hub_definitions` | Pointer to the hub definitions file: the hubs, their members and factors | file | F10 |
| `model_file.aggregate_definitions` | Pointer to the aggregate definitions file: zones, aggregates and interface points | file | F10 |
| `model_file.interface_definitions` | Pointer to the interface definitions file: the interface points' weighted members | file | F10, F11 |
| `model_file.contingency_list` | Pointer to the public contingency list XML | file | F14 |

## Interchange, CTS and market-to-market (`params/interchange.csv`)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `interchange.scheduling_system` | Interchange scheduling system | text | F11 |
| `interchange.net_interchange_cap_margin` | Margin added to anticipated interchange when a cap is set | MW | F11 |
| `interchange.cts_pjm_miso_clearing` | CTS common clearing rule | text | F17 |
| `interchange.cts_engine` | Engine that clears CTS bids | text | F17 |
| `interchange.m2m_penalty_rule` | Rule when one RTO lacks redispatch on a coordinated flowgate | text | F17, F6 |
| `interchange.external_model` | External network is modelled to the needed depth | text | F11 |
| `interchange.pjm_nyiso_cts_in_manual11` | PJM-NYISO CTS rules are not in Manual 11 | flag | F17 |

## Public data access and PJM's terms (`params/data_access.csv`)

A record of PJM's terms for the files a person downloads; nothing in this package fetches.

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `access.dataminer_website_login` | The Data Miner 2 website needs no login | text | F19 |
| `access.dataminer_api_key` | PJM's API needs a registered key (never called here) | text | F19 |
| `access.dataminer_embedded_key_use` | The key embedded in the website must not be used | text | F19 |
| `access.rate_limit_non_member` | Non-member access limit | requests/minute | F19 |
| `access.website_csv_row_limit` | Rows per website CSV export | rows | F19 |
| `access.republish_non_members` | Non-members may not republish data or derivatives | text | F19 |
| `access.history_five_minute_lmp` | Days of five-minute LMP in the standard feed | days | F19 |
| `access.history_hourly_lmp` | Days of hourly LMP in the standard feed | days | F19 |
| `access.masked_offer_lag` | Delay before masked offers are posted | text | F19, F12 |
| `access.masked_offer_attribution` | Never attribute masked offers to units or locations | text | F12, F19 |
| `access.ceii_requests` | Never request CEII | text | F19, F20 |
| `access.static_files_terms` | Static pjm.com files: no login, no licence conferred | text | F19 |
| `access.confidential_data` | Data PJM does not publish | text | F12, F19 |
| `access.oasis_edart_login` | Transmission outage portals need a login; not used | text | F19 |

## Gaps: what the market definition needs and the tables do not hold

The `Market` in `src/chatlmp_pjm/market.py` is built from the keys above. These are the items it needed and could not read from a cited row. Each is left out of the definition or stubbed, never filled with an uncited number.

- **Regulation as a reserve product.** No row gives a regulation requirement, response time or curve (regulation is committed by ASO, `regulation.rt_commitment`). The `Market` has no regulation product until such rows exist; regulation prices are not decomposed.
- **RAC and intraday commitment penalties.** No source gives the constraint penalty factors of the RAC run. Its run names the penalty table `rac`, which `rules/penalties.py` leaves unresolved.
- **Per-constraint penalty override buffer.** OA Sch.1 5.6.3 describes a revised factor with a "typical" 25% buffer. Not a row (it is described as typical, not fixed); `rules/penalties.py` takes the buffer as an argument.
- **Rows dated by the document read** (for example `reserve.sync_response_time`). A back-cast of a day before such a row keeps the market's structure through `tables.Reads.structure` (first row, listed by `market.structure_backfill`); nothing was checked for that earlier day. Prices, penalties and quantities are never backfilled: `model.dated.resolve` refuses a day with no row.
- **Published rounding of the LMP components.** The Data Miner guide does not state the decimals of `total_lmp_*` and its components. The E0 rung uses the shared default (0.01) until the first recorded file shows it (open: first data test, with `loss.component_names`).
- **A reserve sub-zone's 30-minute requirement.** Not modelled by default (`reserve.subzone_30min_default`), and no source read gives its quantity when it is (the 3,000 MW floor is the RTO's). `rules/reserves.py` `30min_subzone` refuses rather than borrow the RTO rule.
- **Per-interval inputs, not parameters.** The most severe single contingency, the largest gas-pipeline contingency, the extended MW during alerts, which sub-zone is active, and the sub-zone bus lists are published series or posted files. The reserve builders in `rules/reserves.py` take them as arguments.
- **Hubs, zones, interface points, aggregates and pnodes.** No row lists them: their names, ids, members and weights are in PJM's model files (`model_file.*`), which you save yourself, and the `Market` names no such location. The data ops find them in those files and in the price files by name and type (`locations.py`); nodes come from the node registry you build from those files (F20).
- **The IMO interface factors.** A combination of other interfaces' weights, posted in a separate PJM file this package does not read.
- **The real-time market-to-market penalty** stays open (the OA and Manual 11 disagree). The `rt_m2m` penalty class uses the OA default `tcpf.rt_m2m_oa_default`; `tcpf.rt_m2m_manual11_reading` is kept for the comparison.
