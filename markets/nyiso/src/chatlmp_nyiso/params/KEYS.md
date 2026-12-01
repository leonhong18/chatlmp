# Parameter keys

Every key in `params/*.csv`, what it means, its unit, and the shared-engine features that will consume it. Feature numbers: F1 price components, F2 marginal losses, F3 areas and links, F4 reserve framework, F5 run framework, F6 soft constraints and penalties, F7 fast-start pricing, F8 multi-pass day-ahead, F9 multi-interval look-ahead, F10 aggregate pricing, F11 external areas, F12 masked-supply back-cast, F14 network-at-the-point inference, F15 mitigation, F16 timeline and settlement, F18 versioned parameters, F19 data hosts and terms, F20 node matching, F21 offer-curve semantics, F22 aggregate-injection rows.

Key naming: `<topic>.<subject>.<name>`; a unit suffix (`_usd_mwh`, `_mw`, `_min`) is part of the key where the value is a number. A key can have several rows with different `effective_from`; read it with a date lookup, never by taking the last row. `tests/test_params.py` fails if a key is missing from this file.

Name rows (`*.name`, `losses.reference_bus.posted_name`) cite the tariff table or manual figure that names the zone or proxy bus in that spelling (the eleven load zones: Manual 11's Figure 9). A name no governing document read names in that spelling says so instead: its `doc` is "No governing document read names it in this spelling", it has no `url`, and its note says it is the name as it appears in NYISO's posted price files, kept so the reader can recognise a user's own file (with the tariff's spelling where the tariff has one). A name row's `effective_from` is the version date of the document it cites or, for a name no document spells, that of the tariff row defining the zone or bus (the note says which); neither is shown to be the start of the name.

## caps.csv - Offer caps and floors

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `caps.cts_interface_bid.max_usd_mwh` | Maximum price of a real-time CTS interface bid (spread bid). | $/MWh | F21 |
| `caps.cts_interface_bid.min_usd_mwh` | Minimum price of a real-time CTS interface bid; -$1,000 is the highest scheduling priority. | $/MWh | F21 |
| `caps.energy_offer.max_default_usd_mwh` | Maximum incremental energy and minimum-generation offer unless a verified cost-based reference level is higher (then up to the pricing cap). | $/MWh | F21 |
| `caps.energy_offer.max_pricing_usd_mwh` | Hard ceiling on energy and minimum-generation offers for commitment, dispatch and price setting; verified higher costs are paid only through BPCG. | $/MWh | F21 |
| `caps.energy_offer.min_usd_mwh` | Floor on energy and minimum-generation offers; lower offers are rejected. | $/MWh | F21 |
| `caps.energy_offer.reference_level_above_1000` | How a verified cost-based reference level interacts with the $1,000 default cap. | rule | F15 |
| `caps.export_sink_price_cap.max_usd_mwh` | Maximum price of a sink price cap bid to export energy. | $/MWh | F21 |
| `caps.export_sink_price_cap.min_usd_mwh` | Minimum price of a sink price cap bid to export energy. | $/MWh | F21 |
| `caps.import_decremental.max_usd_mwh` | Maximum price of a decremental bid to import energy. | $/MWh | F21 |
| `caps.import_decremental.min_usd_mwh` | Minimum price of a decremental bid to import energy. | $/MWh | F21 |
| `caps.price_cap_load_bid.max_usd_mwh` | Maximum price of a day-ahead price cap load bid. | $/MWh | F21 |
| `caps.price_cap_load_bid.min_usd_mwh` | Minimum price of a day-ahead price cap load bid. | $/MWh | F21 |
| `caps.regulation_bid.min_usd_mw` | Minimum price of a regulation capacity or movement bid. | $/MW | F21 |
| `caps.reserve_availability_bid.rt_usd_mw` | Real-time reserve availability bid price assigned to every supplier. | $/MW | F4 |
| `caps.virtual_bid.max_usd_mwh` | Maximum price of a day-ahead virtual load or virtual supply bid. | $/MWh | F21 |
| `caps.virtual_bid.min_usd_mwh` | Minimum price of a day-ahead virtual load or virtual supply bid. | $/MWh | F21 |
| `caps.wheel_through_decremental.max_usd_mwh` | Maximum price of a decremental bid to schedule a wheel through NYCA. | $/MWh | F21 |
| `caps.wheel_through_decremental.min_usd_mwh` | Minimum price of a decremental bid to schedule a wheel through NYCA. | $/MWh | F21 |

## penalties.csv - Transmission shortage cost (constraint penalties)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `penalties.tsc.applied_collectively` | Whether the curve is applied once per facility/interface rather than per contingency constraint. | bool | F6 |
| `penalties.tsc.crm_default_mw` | Default constraint reliability margin (CRM) of a transmission facility or interface. | MW | F6 |
| `penalties.tsc.crm_identified_facility_mw` | Margin normally assigned to Identified Facilities in export-constrained generation pockets. | MW | F6 |
| `penalties.tsc.limit_relax_margin_mw` | Margin added when a constraint limit is relaxed to the achievable flow. | MW | F6 |
| `penalties.tsc.max_shadow_price_usd_mwh` | Overall ceiling on any transmission constraint shadow price. | $/MWh | F6 |
| `penalties.tsc.nonstandard_crm_list` | Placeholder for the posted list of non-standard constraint reliability margins. | list | F6; F14 |
| `penalties.tsc.step1.cum_fraction_of_crm` | Upper edge of step 1 of the six-step transmission shortage curve, as a cumulative fraction of the CRM. | fraction | F6 |
| `penalties.tsc.step1.price_usd_mwh` | Price of step 1 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step2.cum_fraction_of_crm` | Upper edge of step 2 of the six-step transmission shortage curve, as a cumulative fraction of the CRM. | fraction | F6 |
| `penalties.tsc.step2.price_usd_mwh` | Price of step 2 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step3.cum_fraction_of_crm` | Upper edge of step 3 of the six-step transmission shortage curve, as a cumulative fraction of the CRM. | fraction | F6 |
| `penalties.tsc.step3.price_usd_mwh` | Price of step 3 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step4.cum_fraction_of_crm` | Upper edge of step 4 of the six-step transmission shortage curve, as a cumulative fraction of the CRM. | fraction | F6 |
| `penalties.tsc.step4.price_usd_mwh` | Price of step 4 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step5.cum_fraction_of_crm` | Upper edge of step 5 of the six-step transmission shortage curve, as a cumulative fraction of the CRM. | fraction | F6 |
| `penalties.tsc.step5.price_usd_mwh` | Price of step 5 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step6.price_usd_mwh` | Price of step 6 of the six-step transmission shortage curve. | $/MWh | F6 |
| `penalties.tsc.step_mw_rounding` | Rounding rule for step MW sizes. | rule | F6 |
| `penalties.tsc.temporary_modification_max_days` | Maximum length of a temporary change to shortage costs. | days | F6 |
| `penalties.tsc.zero_margin_cap_usd_mwh` | Shadow price cap for constraints on zero-margin facilities and interfaces. | $/MWh | F6 |
| `penalties.tsc_identified.step1.price_usd_mwh` | Price of step 1 of the Identified Facility (generation pocket) shortage curve. | $/MWh | F6 |
| `penalties.tsc_identified.step2.price_usd_mwh` | Price of step 2 of the Identified Facility (generation pocket) shortage curve. | $/MWh | F6 |
| `penalties.tsc_legacy.step1.mw` | Size of step 1 of the legacy two-step transmission shortage curve. | MW | F6 |
| `penalties.tsc_legacy.step1.price_usd_mwh` | Price of step 1 of the legacy two-step curve. | $/MWh | F6 |
| `penalties.tsc_legacy.step2.mw` | Size of step 2 of the legacy two-step curve. | MW | F6 |
| `penalties.tsc_legacy.step2.price_usd_mwh` | Price of step 2 of the legacy two-step curve. | $/MWh | F6 |

## demand_curves.csv - Reserve and regulation demand curves

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `odrc.flexibility.max_days` | Maximum duration of a temporary curve change. | days | F4; F18 |
| `odrc.scarcity.price_usd_mw` | Price of the Scarcity Reserve Demand Curve. | $/MW | F4 |
| `odrc.spin.east.price_usd_mw` | Demand-curve price for EAST spinning reserve up to target. | $/MW | F4 |
| `odrc.spin.li.price_usd_mw` | Demand-curve price for Long Island spinning reserve up to target. | $/MW | F4 |
| `odrc.spin.nyc.price_usd_mw` | Demand-curve price for NYC spinning reserve up to target. | $/MW | F4 |
| `odrc.spin.nyca.price_usd_mw` | Demand-curve price for NYCA total 10-minute spinning reserve, up to the target level; $0 above target. | $/MW | F4 |
| `odrc.spin.seny.price_usd_mw` | Demand-curve price for SENY spinning reserve up to target. | $/MW | F4 |
| `odrc.t10.east.price_usd_mw` | EAST 10-minute reserve demand-curve price up to target minus URR. | $/MW | F4 |
| `odrc.t10.east.urr_band_price_usd_mw` | EAST 10-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t10.li.price_usd_mw` | LI 10-minute reserve demand-curve price up to target minus URR. | $/MW | F4 |
| `odrc.t10.li.urr_band_price_usd_mw` | LI 10-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t10.nyc.price_usd_mw` | NYC 10-minute reserve demand-curve price up to target minus URR. | $/MW | F4 |
| `odrc.t10.nyc.urr_band_price_usd_mw` | NYC 10-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t10.nyca.price_usd_mw` | NYCA total 10-minute reserve demand-curve price up to target minus URR. | $/MW | F4 |
| `odrc.t10.nyca.urr_band_price_usd_mw` | NYCA 10-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t10.seny.price_usd_mw` | SENY 10-minute reserve demand-curve price up to target. | $/MW | F4 |
| `odrc.t30.east.price_usd_mw` | EAST 30-minute reserve demand-curve price up to target. | $/MW | F4 |
| `odrc.t30.east.urr_band_price_usd_mw` | EAST 30-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t30.li.price_usd_mw` | LI 30-minute reserve demand-curve price. | $/MW | F4 |
| `odrc.t30.li.urr_band_price_usd_mw` | LI 30-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t30.nyc.price_usd_mw` | NYC 30-minute reserve demand-curve price. | $/MW | F4 |
| `odrc.t30.nyc.urr_band_price_usd_mw` | NYC 30-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t30.nyca.bp1_mw` | Shortfall breakpoint 1 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp2_mw` | Shortfall breakpoint 2 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp3_mw` | Shortfall breakpoint 3 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp4_mw` | Shortfall breakpoint 4 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp5_mw` | Shortfall breakpoint 5 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp6_mw` | Shortfall breakpoint 6 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp7_mw` | Shortfall breakpoint 7 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.bp8_mw` | Shortfall breakpoint 8 of the NYCA 30-minute reserve staircase. | MW | F4 |
| `odrc.t30.nyca.step1.price_usd_mw` | Price of step 1 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step2.price_usd_mw` | Price of step 2 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step3.price_usd_mw` | Price of step 3 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step4.price_usd_mw` | Price of step 4 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step5.price_usd_mw` | Price of step 5 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step6.price_usd_mw` | Price of step 6 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step7.price_usd_mw` | Price of step 7 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step8.price_usd_mw` | Price of step 8 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.step9.price_usd_mw` | Price of step 9 of the NYCA 30-minute reserve staircase. | $/MW | F4 |
| `odrc.t30.nyca.urr_band_price_usd_mw` | NYCA 30-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `odrc.t30.nyca_legacy.bp1_mw` | Shortfall breakpoint 1 of the legacy NYCA 30-minute curve. | MW | F4 |
| `odrc.t30.nyca_legacy.bp2_mw` | Shortfall breakpoint 2 of the legacy NYCA 30-minute curve. | MW | F4 |
| `odrc.t30.nyca_legacy.bp3_mw` | Shortfall breakpoint 3 of the legacy NYCA 30-minute curve. | MW | F4 |
| `odrc.t30.nyca_legacy.step1.price_usd_mw` | Price of step 1 of the legacy NYCA 30-minute curve. | $/MW | F4 |
| `odrc.t30.nyca_legacy.step2.price_usd_mw` | Price of step 2 of the legacy NYCA 30-minute curve. | $/MW | F4 |
| `odrc.t30.nyca_legacy.step3.price_usd_mw` | Price of step 3 of the legacy NYCA 30-minute curve. | $/MW | F4 |
| `odrc.t30.nyca_legacy.step4.price_usd_mw` | Price of step 4 of the legacy NYCA 30-minute curve. | $/MW | F4 |
| `odrc.t30.seny.incr_step.max_mw` | Maximum MW of the SENY incremental 30-minute reserve target (ISO-set); starts 2021-06-17. | MW | F4 |
| `odrc.t30.seny.incr_step.price_usd_mw` | Price of SENY 30-minute quantities up to the target minus the incremental target; starts 2021-06-17. | $/MW | F4 |
| `odrc.t30.seny.price_usd_mw` | SENY 30-minute reserve demand-curve price: $500 single step before 2021-06-17; from then the price of the incremental slice below the target ($25, $40 from 2021-07-13). | $/MW | F4 |
| `odrc.t30.seny.urr_band_price_usd_mw` | SENY 30-minute price inside the uncertainty-reserve band. | $/MW | F4 |
| `regdc.bp1_mw` | Regulation demand curve breakpoint 1 (MW short of target). | MW | F4 |
| `regdc.bp2_mw` | Regulation demand curve breakpoint 2 (MW short of target). | MW | F4 |
| `regdc.step1.price_usd_mw` | Regulation demand curve price, step 1. | $/MW | F4 |
| `regdc.step2.price_usd_mw` | Regulation demand curve price, step 2. | $/MW | F4 |
| `regdc.step3.price_usd_mw` | Regulation demand curve price, step 3. | $/MW | F4 |

## reserves.csv - Reserve requirements and the uncertainty reserve

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `reserves.cascade.higher_quality_counts_for_lower` | Whether a higher-quality reserve product satisfies lower-quality requirements. | bool | F4 |
| `reserves.dynamic_reserves.live` | Whether the Dynamic Reserves design is in effect. | bool | F4 |
| `reserves.east.spin10.mw` | EAST 10-minute spinning requirement. | MW | F4 |
| `reserves.east.t10.mw` | EAST 10-minute total requirement. | MW | F4 |
| `reserves.east.t30.mw` | EAST 30-minute total requirement. | MW | F4 |
| `reserves.largest_contingency_mw` | Most severe NYCA operating capability loss 'A'; basis of the NYCA reserve requirements. | MW | F4 |
| `reserves.li.spin10.mw` | Long Island 10-minute spinning requirement (none). | MW | F4 |
| `reserves.li.t10.mw` | Long Island 10-minute total requirement. | MW | F4 |
| `reserves.li.t30.max_mw` | Long Island 30-minute total requirement, high end of its range. | MW | F4 |
| `reserves.li.t30.min_mw` | Long Island 30-minute total requirement, low end of its range. | MW | F4 |
| `reserves.nyc.chpe_requirement_increase` | Status of a higher NYC reserve requirement after CHPE. | status | F4 |
| `reserves.nyc.spin10.mw` | NYC 10-minute spinning requirement (none). | MW | F4 |
| `reserves.nyc.t10.mw` | NYC 10-minute total requirement; zero during Thunderstorm Alerts. | MW | F4 |
| `reserves.nyc.t30.mw` | NYC 30-minute total requirement; zero during Thunderstorm Alerts. | MW | F4 |
| `reserves.nyca.spin10.fraction_of_A` | NYCA 10-minute spinning requirement as a fraction of A. | fraction | F4 |
| `reserves.nyca.t10.fraction_of_A` | NYCA 10-minute total requirement as a fraction of A. | fraction | F4 |
| `reserves.nyca.t30.fraction_of_A` | NYCA 30-minute total requirement as a fraction of A. | fraction | F4 |
| `reserves.products` | Reserve and regulation products priced by NYISO. | list | F4 |
| `reserves.region.east.zones` | Load zones belonging to reserve region EAST. | zone letters | F4 |
| `reserves.region.li.zones` | Load zones belonging to reserve region LI. | zone letters | F4 |
| `reserves.region.nyc.zones` | Load zones belonging to reserve region NYC. | zone letters | F4 |
| `reserves.region.nyca.zones` | Load zones belonging to reserve region NYCA. | zone letters | F4 |
| `reserves.region.seny.zones` | Load zones belonging to reserve region SENY. | zone letters | F4 |
| `reserves.seny.incremental_target` | Placeholder for the SENY incremental 30-minute target actually used. | MW | F4 |
| `reserves.seny.spin10.mw` | SENY 10-minute spinning requirement (none). | MW | F4 |
| `reserves.seny.t10.mw` | SENY 10-minute total requirement (none). | MW | F4 |
| `reserves.seny.t30.hb00_05.mw` | SENY 30-minute total requirement for hours beginning HB 0-5. | MW | F4 |
| `reserves.seny.t30.hb06.mw` | SENY 30-minute total requirement for hours beginning HB 6. | MW | F4 |
| `reserves.seny.t30.hb07_21.mw` | SENY 30-minute total requirement for hours beginning HB 7-21. | MW | F4 |
| `reserves.seny.t30.hb22.mw` | SENY 30-minute total requirement for hours beginning HB 22. | MW | F4 |
| `reserves.seny.t30.hb23.mw` | SENY 30-minute total requirement for hours beginning HB 23. | MW | F4 |
| `reserves.thunderstorm_alert.zeroes` | Reserve requirements set to zero while a Thunderstorm Alert is in effect. | list | F4; F5 |
| `reserves.urr.coverage_probability` | Target probability behind the Uncertainty Reserve Requirement. | probability | F4 |
| `reserves.urr.dam_applies_to` | Which DAM reserve requirements include the URR. | rule | F4 |
| `reserves.urr.enabled` | First effective date of Uncertainty Reserve Requirements in DAM and RT. | bool | F4; F18 |
| `reserves.urr.mw_by_hour` | Placeholder for the hourly URR MW series. | MW | F4; F12 |
| `reserves.urr.rt_applies_to` | Which RT reserve requirements include the URR. | rule | F4 |
| `reserves.product.spin10.response_min` | Response time of 10-minute spinning reserve. | minutes | F4 |
| `reserves.product.spin10.online` | Whether on-line (synchronized) suppliers can provide 10-minute spinning reserve. | bool | F4 |
| `reserves.product.spin10.offline` | Whether off-line suppliers can provide 10-minute spinning reserve. | bool | F4 |
| `reserves.product.nsr10.response_min` | Response time of 10-minute non-synchronized reserve. | minutes | F4 |
| `reserves.product.nsr10.online` | Whether on-line (synchronized) suppliers can provide 10-minute non-synchronized reserve. | bool | F4 |
| `reserves.product.nsr10.offline` | Whether off-line suppliers can provide 10-minute non-synchronized reserve. | bool | F4 |
| `reserves.product.res30.response_min` | Response time of 30-minute reserve. | minutes | F4 |
| `reserves.product.res30.online` | Whether on-line (synchronized) suppliers can provide 30-minute reserve. | bool | F4 |
| `reserves.product.res30.offline` | Whether off-line suppliers can provide 30-minute reserve. | bool | F4 |

## losses.csv - Reference bus, losses and component signs

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `losses.lbmp.identity` | Tariff price decomposition. | formula | F1; F2 |
| `losses.marginal_losses.priced_dam` | Whether the day-ahead price includes a marginal-loss component. | bool | F2 |
| `losses.marginal_losses.priced_rt` | Whether the real-time price includes a marginal-loss component. | bool | F2 |
| `losses.reference_bus.name` | Reference bus of the LBMP calculation (energy component lambda_R is its system marginal price). | bus | F1; F2 |
| `losses.shift_factors.pjm_nyiso_interchange_split` | How PJM-NYISO interchange is split across its interfaces in shift factors. | rule | F11 |
| `losses.shift_factors.unscheduled_flow_dam` | How expected unscheduled flows enter day-ahead shift and delivery factors. | rule | F2; F11; F14 |
| `losses.reference_bus.posted_name` | Posted name of the reference-bus price row; the market's reference bus id. | name | F1; F2; F20 |

## aggregates.csv - Zones and aggregate pricing

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `aggregates.trading_hub.price` | Price at which Trading Hubs settle. | rule | F10; F16 |
| `aggregates.virtual.location` | Where virtual transactions clear and settle. | rule | F10 |
| `aggregates.zone.rule` | How a zonal LBMP and each of its components is computed. | rule | F10 |
| `aggregates.zone.A.name` | Posted name of internal load zone A; the market's location id. | name | F10; F20 |
| `aggregates.zone.B.name` | Posted name of internal load zone B; the market's location id. | name | F10; F20 |
| `aggregates.zone.C.name` | Posted name of internal load zone C; the market's location id. | name | F10; F20 |
| `aggregates.zone.D.name` | Posted name of internal load zone D; the market's location id. | name | F10; F20 |
| `aggregates.zone.E.name` | Posted name of internal load zone E; the market's location id. | name | F10; F20 |
| `aggregates.zone.F.name` | Posted name of internal load zone F; the market's location id. | name | F10; F20 |
| `aggregates.zone.G.name` | Posted name of internal load zone G; the market's location id. | name | F10; F20 |
| `aggregates.zone.H.name` | Posted name of internal load zone H; the market's location id. | name | F10; F20 |
| `aggregates.zone.I.name` | Posted name of internal load zone I; the market's location id. | name | F10; F20 |
| `aggregates.zone.J.name` | Posted name of internal load zone J; the market's location id. | name | F10; F20 |
| `aggregates.zone.K.name` | Posted name of internal load zone K; the market's location id. | name | F10; F20 |
| `aggregates.external_zone.HQ.name` | Posted name of external zone HQ; the market's location id. | name | F10; F11 |
| `aggregates.external_zone.NPX.name` | Posted name of external zone NPX; the market's location id. | name | F10; F11 |
| `aggregates.external_zone.OH.name` | Posted name of external zone OH; the market's location id. | name | F10; F11 |
| `aggregates.external_zone.PJM.name` | Posted name of external zone PJM; the market's location id. | name | F10; F11 |
| `aggregates.external_zone.HQ.proxy_bus` | The proxy generator bus (`interchange.proxy.<key>`) whose LBMP external zone HQ equals (MST 17.1.5); the external area's reference bus. | key | F10; F11 |
| `aggregates.external_zone.NPX.proxy_bus` | The proxy generator bus (`interchange.proxy.<key>`) whose LBMP external zone NPX equals (MST 17.1.5); the external area's reference bus. | key | F10; F11 |
| `aggregates.external_zone.OH.proxy_bus` | The proxy generator bus (`interchange.proxy.<key>`) whose LBMP external zone OH equals (MST 17.1.5); the external area's reference bus. | key | F10; F11 |
| `aggregates.external_zone.PJM.proxy_bus` | The proxy generator bus (`interchange.proxy.<key>`) whose LBMP external zone PJM equals (MST 17.1.5); the external area's reference bus. | key | F10; F11 |

## interchange.csv - External areas, proxy buses and CTS

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `interchange.cts.bid_lead_min` | Latest time before the hour a CTS interface bid can be entered. | minutes | F11; F16 |
| `interchange.cts.schedule_rule` | CTS scheduling decision rule. | rule | F11 |
| `interchange.cts_isone.enabled` | Coordinated Transaction Scheduling with ISO-NE is in effect. | bool | F3; F11 |
| `interchange.cts_pjm.enabled` | Coordinated Transaction Scheduling with PJM is in effect. | bool | F3; F11 |
| `interchange.proxy.HQ_GEN_CEDARS_PROXY.kind` | Role of proxy bus HQ_GEN_CEDARS_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.HQ_GEN_CHPE_PROXY.kind` | Role of proxy bus HQ_GEN_CHPE_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.HQ_GEN_IMPORT.kind` | Role of proxy bus HQ_GEN_IMPORT: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.HQ_GEN_WHEEL.kind` | Role of proxy bus HQ_GEN_WHEEL: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.NE_GEN_SANDY_PD.kind` | Role of proxy bus N.E._GEN_SANDY PD: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.NPX_GEN_1385_PROXY.kind` | Role of proxy bus NPX_GEN_1385_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.NPX_GEN_CSC.kind` | Role of proxy bus NPX_GEN_CSC: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.OH_GEN_PROXY.kind` | Role of proxy bus OH_GEN_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.PJM_GEN_HTP_PROXY.kind` | Role of proxy bus PJM_GEN_HTP_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.PJM_GEN_KEYSTONE.kind` | Role of proxy bus PJM_GEN_KEYSTONE: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.PJM_GEN_NEPTUNE_PROXY.kind` | Role of proxy bus PJM_GEN_NEPTUNE_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy.PJM_GEN_VFT_PROXY.kind` | Role of proxy bus PJM_GEN_VFT_PROXY: ac_interface, scheduled_line, controllable_import, wheel, hvdc_mtf or internal_bus. | enum | F3; F11 |
| `interchange.proxy_pricing.dynamic_scheduled_rule` | Pricing rule for dynamically scheduled proxy buses. | rule | F11 |
| `interchange.proxy_pricing.noncompetitive_import_ceiling_usd_mwh` | The zero of MST 17.1.6 rules 4 and 6: a non-competitive proxy bus's real-time price is at most this when RTC is import-constrained there and RTC's proxy LBMP is at most zero. | $/MWh | F11 |
| `interchange.proxy_pricing.rt_basis` | How real-time proxy-bus prices are set. | rule | F11 |
| `interchange.proxy.HQ_GEN_CEDARS_PROXY.name` | Posted name of proxy generator bus HQ_GEN_CEDARS_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.HQ_GEN_CHPE_PROXY.name` | Posted name of proxy generator bus HQ_GEN_CHPE_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.HQ_GEN_IMPORT.name` | Posted name of proxy generator bus HQ_GEN_IMPORT; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.HQ_GEN_WHEEL.name` | Posted name of proxy generator bus HQ_GEN_WHEEL; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.NE_GEN_SANDY_PD.name` | Posted name of proxy generator bus NE_GEN_SANDY_PD; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.NPX_GEN_1385_PROXY.name` | Posted name of proxy generator bus NPX_GEN_1385_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.NPX_GEN_CSC.name` | Posted name of proxy generator bus NPX_GEN_CSC; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.OH_GEN_PROXY.name` | Posted name of proxy generator bus OH_GEN_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.PJM_GEN_HTP_PROXY.name` | Posted name of proxy generator bus PJM_GEN_HTP_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.PJM_GEN_KEYSTONE.name` | Posted name of proxy generator bus PJM_GEN_KEYSTONE; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.PJM_GEN_NEPTUNE_PROXY.name` | Posted name of proxy generator bus PJM_GEN_NEPTUNE_PROXY; the market's location id. | name | F3; F11; F20 |
| `interchange.proxy.PJM_GEN_VFT_PROXY.name` | Posted name of proxy generator bus PJM_GEN_VFT_PROXY; the market's location id. | name | F3; F11; F20 |

## timeline.csv - Timeline, passes and disclosure

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `timeline.bid_disclosure.masked` | Whether released bids are masked. | bool | F12 |
| `timeline.bid_disclosure.posting_rule` | Actual posting schedule of masked bid files. | rule | F12; F19 |
| `timeline.bid_disclosure.tariff_lag_months` | Tariff lag for public bid release. | months | F12; F19 |
| `timeline.dam.bid_close_external_local` | Earlier close for some external transaction bids. | local time | F16 |
| `timeline.dam.bid_close_local` | Day-ahead bid close. | local time | F16; F8 |
| `timeline.dam.passes` | Day-ahead SCUC passes. | list | F8 |
| `timeline.dam.price_setting_pass` | Pass that sets day-ahead prices. | pass | F8; F5 |
| `timeline.dam.results_post_by_local` | Latest day-ahead results posting time. | local time | F16 |
| `timeline.dam.settlement_interval_min` | Day-ahead price interval. | minutes | F16 |
| `timeline.ordc_revision.effective` | Date the reserve demand curves changed shape. | date | F18 |
| `timeline.rt.settlement_weight` | Weighting of real-time prices in settlement. | rule | F16 |
| `timeline.rtc.binding_lead_min` | Lead times of binding RTC commitments. | minutes | F9; F11 |
| `timeline.rtc.commit_start_up_max_min` | Longest start-up time RTC can commit. | minutes | F9; F7 |
| `timeline.rtc.horizon_min` | RTC look-ahead length. | minutes | F9 |
| `timeline.rtc.horizon_points` | Number of RTC look-ahead points. | points | F9 |
| `timeline.rtc.interval_min` | RTC run cadence. | minutes | F9; F16 |
| `timeline.rtd.horizon_min` | RTD look-ahead lengths. | minutes | F9 |
| `timeline.rtd.interval_min` | RTD run cadence. | minutes | F9; F16 |
| `timeline.rtd.pricing_pass` | RTD pass that sets real-time prices. | pass | F5; F7 |
| `timeline.rtd.steps` | Time points in an RTD run. | steps | F9 |
| `timeline.rtd_cam.horizon_min` | RTD-CAM run length. | minutes | F9; F16 |
| `timeline.tsc_six_step.effective` | Date the six-step transmission shortage curve replaced the two-step one. | date | F18; F6 |
| `timeline.urr.tariff_effective` | The effective date on the tariff page that carries the uncertainty-reserve curves (the other end of the open go-live window). | date | F4 |
| `timeline.urr.first_market_day` | First market day with Uncertainty Reserve Requirements. | date | F18 |
| `timeline.dam.schedule_only_passes` | Day-ahead passes after the price-setting pass that set schedules but not prices. | list | F8 |

## fast_start.csv - Fast-start pricing

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `fast_start.dam_scheduling.enabled` | Fast-start scheduling and pricing in the day-ahead market. | bool | F7; F8 |
| `fast_start.duct_firing.limiting_participation_flag` | Duct-firing participation limit for combined cycles. | bool | F7; F15 |
| `fast_start.eligibility.min_run_time_max_h` | Longest minimum run time of an eligible fast-start unit. | hours | F7 |
| `fast_start.eligibility.start_up_max_min` | Longest start-up time of an eligible fast-start unit. | minutes | F7 |
| `fast_start.pricing.adjusted_cost` | Adjusted dispatch cost used for fast-start pricing. | rule | F7 |
| `fast_start.pricing.dispatch_range` | How fast-start units are modeled for pricing. | rule | F7; F5 |
| `fast_start.pricing.econ_min_relaxation_pct` | Relaxation of the economic minimum in the pricing pass. | percent | F7 |
| `fast_start.rt.startup_cost_window_min` | Real-time window over which start-up cost enters the adjusted cost. | minutes | F7 |
| `fast_start.rt_pricing.enabled` | Enhanced fast-start pricing in real time. | bool | F7 |
| `fast_start.rtd_ten_minute_units.downward_ramp` | Downward ramp assumed for RTD-committed 10-minute units in pricing. | MW/min | F7 |

## mitigation.csv - Market power mitigation thresholds

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `mitigation.amp.dam_sub_passes` | Automated mitigation sub-passes in day-ahead Pass 1. | list | F15; F8 |
| `mitigation.amp.rt` | Real-time automated mitigation. | rule | F15 |
| `mitigation.constrained_area.formula` | Tighter energy-offer threshold in constrained areas. | formula | F15 |
| `mitigation.constrained_area.shadow_price_trigger_usd_mwh` | Shadow price above which a constrained-area threshold applies. | $/MWh | F15 |
| `mitigation.economic_withholding.energy_exempt_below_usd_mwh` | Offers below this are not economic withholding. | $/MWh | F15 |
| `mitigation.economic_withholding.energy_pct` | Energy and minimum-generation offer increase threshold, percent. | percent | F15 |
| `mitigation.economic_withholding.energy_usd_mwh` | Energy and minimum-generation offer increase threshold, dollars. | $/MWh | F15 |
| `mitigation.economic_withholding.reserve_reg_capacity_pct` | Reserve and regulation capacity offer increase threshold, percent. | percent | F15 |
| `mitigation.economic_withholding.reserve_reg_capacity_usd_mw` | Reserve and regulation capacity offer increase threshold, dollars. | $/MW | F15 |
| `mitigation.economic_withholding.startup_pct` | Start-up offer increase threshold. | percent | F15 |
| `mitigation.economic_withholding.time_param_hours` | Time-based offer parameter increase threshold. | hours | F15 |
| `mitigation.impact.bpcg_pct` | Market impact threshold, increase in daily BPCG payment. | percent | F15 |
| `mitigation.impact.lbmp_pct` | Market impact threshold, percent change in price. | percent | F15 |
| `mitigation.impact.lbmp_usd_mwh` | Market impact threshold, dollars. | $/MWh | F15 |
| `mitigation.physical_withholding.mw_of_capability` | Physical withholding threshold, MW of unit capability. | MW | F15 |
| `mitigation.physical_withholding.mw_of_party_capability` | Physical withholding threshold, MW of a market party's total capability. | MW | F15 |
| `mitigation.physical_withholding.pct_of_capability` | Physical withholding threshold, percent of unit capability. | percent | F15 |
| `mitigation.physical_withholding.pct_of_party_capability` | Physical withholding threshold, percent of a market party's total capability. | percent | F15 |
| `mitigation.uneconomic_production.rule` | Uneconomic production threshold. | rule | F15 |

## offers.csv - Offer format

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `offers.gen.curve_points` | Maximum points in a generator energy offer curve. | points | F21; F12 |
| `offers.released_columns_missing` | What the released bid files do not contain. | list | F12 |
| `offers.reserve_offer_products` | Reserve and regulation offer fields in released bids. | list | F21; F12 |
| `offers.startup.steps` | Steps in the start-up cost table. | steps | F21; F12 |

## settlement.csv - Settlement

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `settlement.bpcg.basis` | BPCG evaluation basis. | rule | F16 |
| `settlement.lbmp.components_for_settlement` | Component sum used in balancing energy settlement. | formula | F1; F16 |
| `settlement.regulation.rt_capacity_price` | How the real-time regulation capacity price is derived. | rule | F4; F16 |
| `settlement.regulation_movement_multiplier` | Regulation Movement Multiplier. | multiplier | F4; F16 |
| `settlement.rt.energy_basis` | Real-time energy settlement formula. | rule | F16 |
| `settlement.virtual.rt_price` | Price against which virtual transactions settle. | rule | F16 |

## data_hosts.csv - Public data hosts and terms

A record of where NYISO posts its public files and the terms read, for a person downloading them by hand. This package
fetches nothing; nothing reads these keys to contact a host.

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `data_hosts.bids.release` | Path of masked bid files. | path | F19; F12 |
| `data_hosts.mis.base` | Legacy public host. | url | F19 |
| `data_hosts.terms.reuse` | Terms of reuse for NYISO public data. | text | F19 |

## References the market definition holds that are not parameter rows

The market definition (`chatlmp_nyiso/market.py`) reads its values from the keys above. Some of its fields name what the clearing packages resolve per interval; besides a parameter key, such a field holds one of these (all checked by `tests/test_market.py`).

**Series** (`market.series()`): published or fitted time series, supplied by the data adapters (`data/`) and the node registry (`nodes/`), never stored here.

| Series | Meaning | Unit | Consumed by |
|---|---|---|---|
| `series:zone_load_buses.<A-K>` | Load buses of an internal zone and their MW weights. P-20 lists load names only; the weights are unpublished and are fitted. | MW weights | F10; F20 |
| `series:interface.<proxy>.export_mw` | Transfer limit from NYCA to the external area at a proxy bus (P-8 ATC/TTC, P-32). | MW | F3; F11 |
| `series:regulation.target_mw` | Hourly NYCA regulation target. | MW | F4 |
| `series:interface.<proxy>.import_mw` | Transfer limit from the external area into NYCA at a proxy bus (P-8 ATC/TTC, P-32). | MW | F3; F11 |

**Builders** (`chatlmp_nyiso.rules.builders()`, named `builder:<id>` in a field): rule functions that combine keys, each listing the keys it reads: `nyiso.curve.<kind>.<region>` and `nyiso.curve.regulation` (demand curves), `nyiso.req.<region>.<kind>` (requirement MW that combine keys), `nyiso.tsc` (the shortage-cost class by day and facility), `nyiso.amp.dam` and `nyiso.amp.rt` (mitigation, stubs), `nyiso.dam.passes` (the pass graph), `nyiso.transform.fast_start_flexible`, `nyiso.proxy.rt_price`.

## Reader conventions kept in code, not in these tables

No document in `docs/sources.md` states them, so they are this package's own choices, unverified and checked by E0 and
E1 on the user's files every run (`rules/components.py` docstring): the posted signs (`POSTED_LOSS_SIGN` 1,
`POSTED_CONGESTION_SIGN` -1, `POSTED_CONSTRAINT_COST_SIGN` -1), the identity tolerances (`IDENTITY_TOLERANCE`, $0.01
day ahead, $0.02 real time) and the files' clock (`market.DISPLAY_TZ`, America/New_York). `market.ZONE_WEIGHTS_PUBLISHED`
(false) records that no published load-bus weights were found, so zones are fitted and marked inferred.

## Gaps found while building the market definition

- **Interface ramp limits** at proxy buses are not in the tables, so the proxy links carry no `ramp`.
- **Non-competitive and CTS-enabled proxy buses** (MST 4.4.4 table) are not in the tables; `rules.proxy_external` takes them as arguments.
- **The SENY incremental 30-minute target** (`reserves.seny.incremental_target`, in force from 2021-06-17) is not located, so the SENY curve is one flat step (the incremental-slice price) and the $500 step below it is not placed.
- **The LI 30-minute requirement** is ISO-set inside a published range (`reserves.li.t30.min_mw`, `reserves.li.t30.max_mw`); the MW used are not published.
- **Hourly URR MW** (`reserves.urr.mw_by_hour`): NYISO's manuals (M-2 section 6.8.2, MPUG section 5.5.6) say the day-ahead and real-time values are posted at nyiso.com/power-grid-data, but the file is not identified, so no values are held; the curve and requirement builders take them as input.
- **Earlier start dates.** The product rows (`reserves.product.*`) and many structural rows start on the day their source was read, so the market builds only from 2026-11-07 (`tables.latest_day`); dated rule functions work on any day their keys cover.
