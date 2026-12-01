# IESO parameter keys

> The tables in `params/*.csv` restate and quote IESO's Market Rules, Market Manuals and other IESO documents. That IESO
> content is not licensed under this package's Apache-2.0 licence: IESO grants "a limited, non-exclusive,
> non-sublicensable, non-transferrable licence to use and reproduce the Content", provided its notice is included, and
> every table carries it in its header. Copyright © 2004-2026 Independent Electricity System Operator, all rights
> reserved. This information is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)

Every key in `params/*.csv`, what it means, its unit, and which shared-engine feature (F1 to F22 of the shared market layer) will consume it. A test (`tests/test_params.py`) fails if a key is in a CSV but not listed here, or listed here but not in a CSV.

Conventions: values are plain numbers, `true`/`false`, `HH:MM` times, ISO dates, or short text; lists are separated by `|`. The value `unknown` means the value is an open item (confidence `low`, note starting `open:`). A unit of `text` means the value is a rule written in words, not a number.

**Currency.** Every money unit here is Canadian dollars, written `C$`; nothing is converted. A note that quotes an IESO document keeps what it prints (`$/MWh`), which is also Canadian dollars.

**What `effective_from` means.** It is the date from which the value is known to hold, which is not always when the rule began. For a rule or manual value dated 2025-05-01 (go-live) the value was read in the cited issue, which is later than go-live; earlier issues were not compared unless a note says so. When `effective_from` equals the cited document's version stamp (the date of the file, listing, page or issue read), the date only says when the value was seen, and the note must say it is "known true as of" that date; `tests/test_params.py` checks this and lists its one exception.

**No values from IESO's data files.** The tables hold rules cited to the Market Rules, Market Manuals and other public documents. The report format the readers need (column names, fixed row labels) is code, not a parameter (`data/prices.py`, `reports.py`). Values that IESO publishes in its reports (pricing locations, intertie zones, transmission and intertie limits, prices) are never copied here: the package reads them from the report files you download yourself.

Feature legend:

| F | Feature |
|---|---|
| F1 | Price-component schema, decomposition and post-processing (clipping, re-split) |
| F2 | Marginal losses |
| F3 | Areas and links (radial intertie, NISL, ICP) |
| F4 | Reserve framework (requirement rows, curves, cascade) |
| F5 | Run framework (scheduling run versus pricing run, chained runs) |
| F6 | Soft constraints and penalty tables |
| F7 | Fast-start pricing transforms (IESO has none; no key uses it) |
| F8 | Multi-pass day-ahead orchestration |
| F9 | Multi-interval look-ahead |
| F10 | Aggregate and interface pricing (zones, hubs, OZP) |
| F11 | External areas |
| F12 | Masked, unlocated supply back-cast (IESO has no offers; used to refuse) |
| F13 | Fundamental supply stack |
| F14 | Network-at-the-point inference (shift factors, loss factors, constraint library) |
| F15 | Mitigation interface (what-if only) |
| F16 | Timeline and settlement |
| F17 | Coordination with neighbouring markets (IESO is outside both joint operating agreements; no key uses it) |
| F18 | Versioned rule parameters (look up by date) |
| F19 | Data terms, retention and user-supplied report files |
| F20 | Pricing-node matching |
| F21 | Offer-curve semantics (laminations, floors) |
| F22 | Aggregate-injection rows (intertie limits, NISL) |

The feature numbers are the shared market layer's (`chatlmp-markets`).


## `caps.csv`: price bounds, offer limits and offer floors

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `caps.mmcp` | Maximum market clearing price: highest energy offer/bid price and the upper clip on every LMP. | C$/MWh | F1 F21 |
| `caps.settlement_floor` | Lowest settled energy price; the lower clip on every LMP. | C$/MWh | F1 |
| `caps.offer_floor_energy` | Lowest allowed energy offer price. | C$/MWh | F21 |
| `caps.orp_floor` | Floor on 10S/10N/30R prices. | C$/MW | F1 F4 |
| `caps.morp` | Maximum operating reserve price (upper clip on reserve prices). The training text gives C$2,000 with no unit; a pending proposal prints $/MWh. | C$/MW | F1 F4 |
| `caps.energy_offer_pairs_min` | Minimum laminations per energy offer. | pairs | F21 |
| `caps.energy_offer_pairs_max` | Maximum laminations per energy offer. | pairs | F21 |
| `caps.or_offer_pairs_min` | Minimum laminations per reserve offer. | pairs | F4 F21 |
| `caps.or_offer_pairs_max` | Maximum laminations per reserve offer. | pairs | F4 F21 |
| `caps.offer_floor_flexible_nuclear` | Offer floor for flexible nuclear. | C$/MWh | F21 F15 |
| `caps.offer_floor_solar_wind` | Offer floor for solar and wind (main block). | C$/MWh | F21 F15 |
| `caps.offer_floor_wind_last10pct` | Offer floor for the last 10% of wind capacity. | C$/MWh | F21 F15 |

## `penalties.csv`: constraint-violation penalty prices, scheduling run versus pricing run

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `penalties.sched.or_30t` | Scheduling-run penalty, total 30-minute reserve (30T) and flexibility. | C$/MW | F5 F6 |
| `penalties.sched.or_10t` | Scheduling-run penalty, total 10-minute reserve (10T). | C$/MW | F5 F6 |
| `penalties.sched.or_10s` | Scheduling-run penalty, synchronized 10-minute reserve (10S). | C$/MW | F5 F6 |
| `penalties.sched.area_or_max` | Scheduling-run penalty, maximum area reserve limit. | C$/MW | F5 F6 |
| `penalties.sched.area_or_min` | Scheduling-run penalty, minimum area reserve requirement. | C$/MW | F5 F6 |
| `penalties.sched.energy_under` | Scheduling-run penalty, energy shortfall. | C$/MWh | F5 F6 |
| `penalties.sched.energy_over` | Scheduling-run penalty, energy surplus. | C$/MWh | F5 F6 |
| `penalties.sched.tx_security` | Scheduling-run penalty, transmission security limit. | C$/MW | F5 F6 |
| `penalties.sched.nisl` | Scheduling-run penalty, NISL. | C$/MW | F5 F6 |
| `penalties.sched.cascade_hydro` | Scheduling-run penalty, linked-forebay hydro constraints. | C$/MWh | F5 F6 |
| `penalties.sched.intertie_limit` | Scheduling-run penalty, intertie limit. | C$/MWh | F5 F6 |
| `penalties.sched.daily_energy_limit` | Scheduling-run penalty, daily energy limits. | C$/MWh | F5 F6 |
| `penalties.pric.area_or_max` | Pricing-run penalty, maximum area reserve limit. | C$/MW | F5 F6 |
| `penalties.pric.area_or_min` | Pricing-run penalty, minimum area reserve requirement. | C$/MW | F5 F6 |
| `penalties.pric.energy_under` | Pricing-run penalty, energy shortfall (sets the price in an energy shortage, before the LMP clip). | C$/MWh | F5 F6 |
| `penalties.pric.energy_over` | Pricing-run penalty, energy surplus. | C$/MWh | F5 F6 |
| `penalties.pric.tx_security_minor` | Pricing-run penalty, first segment of the transmission security curve. | C$/MW | F5 F6 |
| `penalties.pric.tx_security_major` | Pricing-run penalty, second segment of the transmission security curve. | C$/MW | F5 F6 |
| `penalties.pric.tx_security_breakpoint` | Exceedance percentage separating the two transmission penalty segments. | % of limit | F5 F6 |
| `penalties.pric.nisl` | Pricing-run penalty, NISL (sets the NISL price component). | C$/MW | F5 F6 |
| `penalties.pric.intertie_limit` | Pricing-run penalty, intertie limit. | C$/MW | F5 F6 |
| `penalties.pric.daily_energy_limit` | Pricing-run penalty, daily energy limits. | C$/MWh | F5 F6 |
| `penalties.pric.max_curve_pairs` | Maximum segments in a pricing-run penalty curve. | pairs | F6 |
| `penalties.adjustable` | True means penalty values can change without a rule amendment; look values up by date. | bool | F18 F6 |

## `demand_curves.csv`: operating reserve demand curve laminations used by the pricing run

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `demand_curves.or_10s.lam1.price` | 10S (synchronized 10-minute), lamination 1: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_10s.lam1.mw_from` | 10S (synchronized 10-minute), lamination 1: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10s.lam1.mw_to` | 10S (synchronized 10-minute), lamination 1: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10s.lam1.cum_price` | 10S (synchronized 10-minute), lamination 1: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_10s.lam2.price` | 10S (synchronized 10-minute), lamination 2: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_10s.lam2.mw_from` | 10S (synchronized 10-minute), lamination 2: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10s.lam2.mw_to` | 10S (synchronized 10-minute), lamination 2: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10s.lam2.cum_price` | 10S (synchronized 10-minute), lamination 2: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam1.price` | 10T (10S + 10N), lamination 1: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam1.mw_from` | 10T (10S + 10N), lamination 1: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam1.mw_to` | 10T (10S + 10N), lamination 1: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam1.cum_price` | 10T (10S + 10N), lamination 1: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam2.price` | 10T (10S + 10N), lamination 2: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam2.mw_from` | 10T (10S + 10N), lamination 2: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam2.mw_to` | 10T (10S + 10N), lamination 2: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam2.cum_price` | 10T (10S + 10N), lamination 2: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam3.price` | 10T (10S + 10N), lamination 3: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_10t.lam3.mw_from` | 10T (10S + 10N), lamination 3: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam3.mw_to` | 10T (10S + 10N), lamination 3: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_10t.lam3.cum_price` | 10T (10S + 10N), lamination 3: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam1.price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 1: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam1.mw_from` | 30T (10S + 10N + 30R) and OR flexibility, lamination 1: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam1.mw_to` | 30T (10S + 10N + 30R) and OR flexibility, lamination 1: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam1.cum_price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 1: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam2.price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 2: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam2.mw_from` | 30T (10S + 10N + 30R) and OR flexibility, lamination 2: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam2.mw_to` | 30T (10S + 10N + 30R) and OR flexibility, lamination 2: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam2.cum_price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 2: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam3.price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 3: individual lamination price. | C$/MW | F4 F6 |
| `demand_curves.or_30t.lam3.mw_from` | 30T (10S + 10N + 30R) and OR flexibility, lamination 3: lower end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam3.mw_to` | 30T (10S + 10N + 30R) and OR flexibility, lamination 3: upper end of the nominal requirement range. | MW | F4 F6 |
| `demand_curves.or_30t.lam3.cum_price` | 30T (10S + 10N + 30R) and OR flexibility, lamination 3: cumulative price as printed. | C$/MW | F4 F6 |
| `demand_curves.or.max_cumulative_price` | Peak of the reserve shortage curve. | C$/MW | F4 F6 |
| `demand_curves.or.scaling` | How lamination MW ranges follow the requirement. | text | F4 |

## `reserves.csv`: operating reserve products, sizing rules and price cascade

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `reserves.classes` | Reserve products. | list | F4 |
| `reserves.flexibility_30r` | Extra 30-minute reserve requirement exists. | bool | F4 |
| `reserves.rule.total_minimum` | Total reserve rule. | text | F4 |
| `reserves.rule.ten_minute_minimum` | How the 10-minute requirement is sized. | text | F4 |
| `reserves.rule.synchronized_share` | How the 10S share is set (published per hour as TOT10S). | text | F4 |
| `reserves.regional_sharing_max` | Credit for regional reserve sharing. | MW | F4 F11 |
| `reserves.boundary_entity_class` | Class of imported/exported reserve. | text | F4 F3 |
| `reserves.regional_rows` | Regional reserve limit rows. | list | F4 |
| `reserves.price.l30r` | Cascade identity for the 30R price. | text | F4 F1 |
| `reserves.price.l10n` | Cascade identity for the 10N price. | text | F4 F1 |
| `reserves.price.l10s` | Cascade identity for the 10S price. | text | F4 F1 |
| `reserves.price.congestion_term` | What the reserve 'congestion' columns mean. | text | F1 F4 |

## `losses.csv`: marginal losses, reference bus and price clipping/re-split

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `losses.reference_bus` | Single reference bus for LMPs. | text | F2 F1 |
| `losses.lmp_formula` | Component identity for E0. | text | F1 F2 |
| `losses.method` | How the loss factors and offset are formed. | text | F2 |
| `losses.loss_adjustment_term` | Energy balance includes the LossAdj offset. | bool | F2 |
| `losses.exclude_outside_ontario` | No external losses in MLFs. | bool | F2 F11 |
| `losses.pricing_run_mlf` | MLFs are inputs to the pricing LP. | text | F2 F5 |
| `losses.clip.pref_bounds` | Reference price clip. | text | F1 |
| `losses.clip.lmp_bounds` | Nodal price clip. | text | F1 |
| `losses.clip.loss_rescale` | Loss component is rescaled when PRef was clipped. | text | F1 |
| `losses.clip.congestion_resplit` | Congestion residual rule after clipping. | text | F1 |

## `timeline.csv`: market epochs, daily schedule, pass structure and time base

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `timeline.market_design` | Market design epoch before the Market Renewal go-live. | text | F16 F18 |
| `timeline.cutover_suspension_start` | Start of the cutover suspension. | time | F16 |
| `timeline.dam_failed_trade_dates` | Trade dates with no day-ahead market. | dates | F16 F18 |
| `timeline.first_dam_trade_date` | First trade date with a day-ahead market. | date | F16 |
| `timeline.transition_complete` | Date IESO declared the transition complete. | date | F16 |
| `timeline.rt_administered_intervals` | Real-time intervals priced administratively; flag in back-casts. | intervals | F16 F18 F1 |
| `timeline.demand_defect_fix` | Date the Ontario Demand input defect was fixed. | date | F16 F18 |
| `timeline.time_base` | Time base of every IESO file and engine hour. | text | F16 |
| `timeline.dam.adequacy_report` | DAM daily schedule. | EPT | F16 F19 |
| `timeline.dam.window_open` | DAM daily schedule. | EPT | F16 |
| `timeline.dam.limits_publication` | DAM daily schedule. | EPT | F16 F19 |
| `timeline.dam.window_close` | DAM daily schedule. | EPT | F16 |
| `timeline.dam.results_typical` | DAM daily schedule. | EPT | F16 F19 |
| `timeline.dam.results_deadline` | DAM daily schedule. | EPT | F16 |
| `timeline.dam.passes` | Number of DAM passes. | passes | F8 F5 |
| `timeline.dam.pass1.demand` | Demand source in Pass 1. | text | F8 |
| `timeline.dam.pass2.demand` | Demand source in Pass 2. | text | F8 |
| `timeline.dam.pass3.demand` | Demand source in Pass 3. | text | F8 |
| `timeline.dam.price_setting_pass` | Which pass sets settlement prices. | pass | F8 F5 |
| `timeline.demand_forecast_areas` | Areas of the IESO demand forecast. | list | F8 F10 |
| `timeline.pd.cadence` | Pre-dispatch run cadence. | text | F8 F9 |
| `timeline.pd.lookahead_early_runs` | PD look-ahead before the 20:00 run. | text | F9 |
| `timeline.pd.lookahead_late_runs` | PD look-ahead from the 20:00 run. | text | F9 |
| `timeline.rt.interval` | RT dispatch interval. | minutes | F16 F9 |
| `timeline.rt.lookahead_intervals` | Additional look-ahead intervals in RT. | intervals | F9 |
| `timeline.rt.passes` | Number of RT passes. | pass | F5 |

## `aggregates.csv`: pricing locations, zonal prices and virtual hubs

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `aggregates.virtual_hubs` | The nine virtual transaction zones. | list | F10 F20 |
| `aggregates.virtual_hub_count` | Number of virtual hubs. | count | F10 |
| `aggregates.ozp.rule` | How the Ontario Zonal Price is formed. | text | F10 |
| `aggregates.zonal_weights.rule` | Weight rule for zonal and OZP prices. | text | F10 |
| `aggregates.zonal_weights.published` | Whether weights can be read from a public file. | bool | F10 F14 |
| `aggregates.pseudo_unit_blend` | Pseudo-unit price rule: which turbine shares blend its loss and sensitivity factors, by region of operation (minimum loading point range, dispatchable region, duct firing region). | text | F10 F21 |
| `aggregates.virtual_hub_location_format` | How a virtual hub pricing location is named. | text | F10 F20 |

## `interchange.csv`: intertie model and ICP components (the limits come from your own report files)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `interchange.model` | How neighbours are modelled. | text | F3 F11 F22 |
| `interchange.icp_formula` | Intertie price construction. | text | F3 F1 F22 |
| `interchange.schedule_interval` | Intertie scheduling granularity. | minutes | F3 F9 |
| `interchange.nisl_limit` | Hourly net-interchange ramp limit: the normal setting (plus or minus), which the IESO may change; a what-if assumes the value in force. | MW | F22 F3 |
| `interchange.nisl_hour1_exempt` | NISL may be skipped for hour 1 of the DAM. | bool | F22 F8 |
| `interchange.tr_scope` | What transmission rights hedge. | text | F3 F22 |
| `interchange.par_ties` | Ties with phase angle regulators. | list | F11 |

## `virtual.csv`: virtual transaction rules

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `virtual.settlement` | Virtual settlement rule. | text | F10 |
| `virtual.locations_only_hubs` | Virtuals trade at the nine hubs only. | bool | F10 F20 |

## `mitigation.csv`: ex-ante market power mitigation thresholds (what-if only; reference levels are confidential)

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `mitigation.cond.bca_congestion_threshold` | Congestion component above which a resource not in an NCA/DCA is tested under the broad constrained area. | C$/MWh | F15 |
| `mitigation.cond.intertie_border_price_threshold` | IBPThresh: intertie border price threshold for energy. | C$/MWh | F15 |
| `mitigation.cond.org_reserve_threshold` | Reserve LMP above which the global reserve market power condition is tested. | C$/MW | F15 |
| `mitigation.conduct.energy.nca.pct` | Energy conduct threshold, narrow constrained area: percent increase over reference level. | % | F15 |
| `mitigation.conduct.energy.nca.dollars` | Energy conduct threshold, narrow constrained area: dollar increase over reference level. | C$/MWh | F15 |
| `mitigation.conduct.startup.nca.pct` | Start-up offer conduct threshold, narrow constrained area. | % | F15 |
| `mitigation.conduct.snl.nca.pct` | Speed no-load offer conduct threshold, narrow constrained area. | % | F15 |
| `mitigation.conduct.energy.dca.pct` | Energy conduct threshold, dynamic constrained area: percent increase over reference level. | % | F15 |
| `mitigation.conduct.energy.dca.dollars` | Energy conduct threshold, dynamic constrained area: dollar increase over reference level. | C$/MWh | F15 |
| `mitigation.conduct.startup.dca.pct` | Start-up offer conduct threshold, dynamic constrained area. | % | F15 |
| `mitigation.conduct.snl.dca.pct` | Speed no-load offer conduct threshold, dynamic constrained area. | % | F15 |
| `mitigation.conduct.energy.bca.pct` | Energy conduct threshold, broad constrained area: percent increase over reference level. | % | F15 |
| `mitigation.conduct.energy.bca.dollars` | Energy conduct threshold, broad constrained area: dollar increase over reference level. | C$/MWh | F15 |
| `mitigation.conduct.startup.bca.pct` | Start-up offer conduct threshold, broad constrained area. | % | F15 |
| `mitigation.conduct.snl.bca.pct` | Speed no-load offer conduct threshold, broad constrained area. | % | F15 |
| `mitigation.conduct.energy.gmp.pct` | Energy conduct threshold, global market power: percent increase over reference level. | % | F15 |
| `mitigation.conduct.energy.gmp.dollars` | Energy conduct threshold, global market power: dollar increase over reference level. | C$/MWh | F15 |
| `mitigation.conduct.startup.gmp.pct` | Start-up offer conduct threshold, global market power. | % | F15 |
| `mitigation.conduct.snl.gmp.pct` | Speed no-load offer conduct threshold, global market power. | % | F15 |
| `mitigation.conduct.or.local.pct` | Operating reserve conduct threshold, local market power. | % | F15 |
| `mitigation.conduct.or.local.dollars` | Operating reserve conduct threshold, local market power (dollars). | C$/MW | F15 |
| `mitigation.conduct.energy_to_mlp.local.pct` | Energy-to-minimum-loading-point conduct threshold, local. | % | F15 |
| `mitigation.conduct.energy_to_mlp.local.dollars` | Energy-to-minimum-loading-point conduct threshold, local (dollars). | C$/MW | F15 |
| `mitigation.conduct.startup.local.pct` | Start-up conduct threshold, local reserve market power. | % | F15 |
| `mitigation.conduct.snl.local.pct` | Speed no-load conduct threshold, local reserve market power. | % | F15 |
| `mitigation.conduct.or.global.pct` | Operating reserve conduct threshold, global market power. | % | F15 |
| `mitigation.conduct.or.global.dollars` | Operating reserve conduct threshold, global (dollars). | C$/MW | F15 |
| `mitigation.conduct.energy_to_mlp.global.pct` | Energy-to-minimum-loading-point conduct threshold, global. | % | F15 |
| `mitigation.conduct.energy_to_mlp.global.dollars` | Energy-to-minimum-loading-point conduct threshold, global (dollars). | C$/MW | F15 |
| `mitigation.conduct.startup.global_or.pct` | Start-up conduct threshold, global reserve market power. | % | F15 |
| `mitigation.conduct.snl.global_or.pct` | Speed no-load conduct threshold, global reserve market power. | % | F15 |
| `mitigation.conduct.min_offer_energy` | Energy laminations priced below this are excluded from the conduct test. | C$/MWh | F15 |
| `mitigation.conduct.min_offer_or` | Reserve laminations priced below this are excluded from the conduct test. | C$/MW | F15 |
| `mitigation.impact.energy.nca.pct` | Price impact threshold, narrow constrained area: percent LMP increase of the as-offered run over the reference-level run. | % | F15 |
| `mitigation.impact.energy.nca.dollars` | Price impact threshold, narrow constrained area: dollar LMP increase. | C$/MWh | F15 |
| `mitigation.impact.energy.dca.pct` | Price impact threshold, dynamic constrained area: percent LMP increase of the as-offered run over the reference-level run. | % | F15 |
| `mitigation.impact.energy.dca.dollars` | Price impact threshold, dynamic constrained area: dollar LMP increase. | C$/MWh | F15 |
| `mitigation.impact.energy.bca.pct` | Price impact threshold, broad constrained area: percent LMP increase of the as-offered run over the reference-level run. | % | F15 |
| `mitigation.impact.energy.bca.dollars` | Price impact threshold, broad constrained area: dollar LMP increase. | C$/MWh | F15 |
| `mitigation.impact.energy.gmp.pct` | Price impact threshold, global market power: percent LMP increase of the as-offered run over the reference-level run. | % | F15 |
| `mitigation.impact.energy.gmp.dollars` | Price impact threshold, global market power: dollar LMP increase. | C$/MWh | F15 |
| `mitigation.impact.or.global.pct` | Reserve price impact threshold, global market power (percent). | % | F15 |
| `mitigation.impact.or.global.dollars` | Reserve price impact threshold, global market power (dollars). | C$/MW | F15 |
| `mitigation.reference_levels` | Reference levels are not public; mitigation is what-if only. | text | F15 |

## `settlement.csv`: settlement rules for load, generation and out-of-market charges

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `settlement.da_interval` | DA settlement interval. | minutes | F16 |
| `settlement.rt_metering_interval` | RT settlement interval. | minutes | F16 |
| `settlement.ndl_price` | Price non-dispatchable loads pay. | text | F16 F10 |
| `settlement.lfda` | Load forecast deviation adjustment. | text | F16 |
| `settlement.global_adjustment` | GA is not part of any LMP; show separately. | text | F16 |
| `settlement.make_whole.dam` | DAM make-whole programs. | text | F16 |
| `settlement.make_whole.rt_amendment_mr00490` | RT make-whole rule change marker: its effective date and the three items it changes. | text | F16 F18 |
| `settlement.intertie_offer_guarantee` | Status of the intertie offer guarantee in the renewed market (the Real-Time Intertie Offer Guarantee, charge type 1927). | text | F16 |
| `settlement.administrative_pricing_deadline` | How soon prices can be restated administratively. | business days | F16 F1 |

## `data_terms.csv`: public data terms

| Key | Meaning | Unit | Consumed by |
|---|---|---|---|
| `data_terms.licence` | What the IESO licence allows. | text | F19 |
| `data_terms.attribution_notice` | Exact attribution text to print. | text | F19 |
| `data_terms.redistribution` | What may be shipped to others. | text | F19 |
| `data_terms.rate_limit_min_seconds` | Minimum gap between requests to the IESO site when downloading many files (this package fetches nothing). | seconds | F19 |
| `data_terms.no_identification_clause` | Basis of the never-attribute rule. | bool | F12 F19 |
| `data_terms.offers_published` | Offers and bids are never public. | bool | F12 F19 |
| `data_terms.shadow_price_lag_days` | Minimum lag of constraint shadow prices. | calendar days | F19 F14 |

The report format (file names, row labels, column and component names) is not a parameter: it lives in the adapters
as constants (`data/files.py`, `data/prices.py`, `reports.py`).

## Gaps: what the `Market` definition needs that no table holds

The definition (`market.py`) names these instead of a parameter key. Each is a published series or a later package's data, not a rule value; `tests/test_market.py` checks the list.

- **Reserve requirement MW** are published per hour, not set by rule: the 10S, 10-minute and 30-minute totals (`TOT10S`, `TOT10R`, `TOT30R`) in the DA and RT totals reports, and the regional rows (`reserves.regional_rows`) in the area reserve constraint reports. Requirements name them as `series:<name>`; the data adapters supply them from your own files.
- **Operating-reserve regions (`ORREG`)** and their bus membership are named only in the area reserve constraint reports (`series:ORREG`).
- **Aggregate membership and weights** (the OZP's non-dispatchable loads, each virtual hub's nodes) come with the node registry (`registry:*`, built on your machine from your own files); the weights are unpublished (`aggregates.zonal_weights.published`) and must be fitted.
- **Intertie zones and their pricing locations** are read from your own `DAHourlyIntertieLMP` file (`market.build(interties=...)`); with none, the Market has no intertie zones.
- **Intertie and internal interface limits** are published values, so no table holds them: a link's limit is the hourly value from your own `DAIntertieSchedLimits2` file (`<ZONE>N` import, `<ZONE>X` export, under the stem `<zone>.import` / `<zone>.export`), and the all-in-service operating limits are in your own `TxLimitsAllInService0to34Days` file (`data.system.interface_limits`). A what-if with neither must state the limit it assumes; otherwise it fails with `MissingLimit`. Report rows no link carries (a joint limit over several zones, a zone with no pricing location) are left out and named (`rules.interchange.stem_hourly`, `published_hourly`).
- **Whether flexibility 30-minute reserve is its own requirement row** (with its own dual) or part of the 30-minute total is not stated; the definition folds it into the 30-minute requirement (`reserves.flexibility_30r`).