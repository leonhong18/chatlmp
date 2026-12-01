# Governing documents and sources

What the parameter tables in `src/chatlmp_miso/params/` are built from, with versions, effective dates and URLs. Every CSV row names one of these documents, a version and a section.

**How these are cited.** Nothing in this repository fetches from MISO: MISO's website terms forbid automated access (see `access.csv`). The documents below are MISO's public governing documents, cited by their public URL, MISO's own stakeholder material (the Market Subcommittee decks, the Fast Start Pricing / ELMP deck and the November 2024 Updated Shortage Pricing White Paper, section 4), and non-MISO public sources (FERC, the market monitor, a MISO deck hosted by PJM). No row is read off one of MISO's data files (prices, constraints, node lists). The live tariff page is a JavaScript application, so tariff text reached the tables only through FERC orders and MISO stakeholder redlines.

**How the copies were obtained.** Every MISO-authored document behind the parameter rows and the readers was read from a copy first obtained by an automated download, before MISO's terms were read: the manuals, the Readers' Guides, the terms page, two MISO tariff redlines, and MISO's stakeholder material, namely the Market Subcommittee decks (Shortage Pricing Go-Live Update, 2025-08-21; MSC-2026-1, 2026-02-19), the Fast Start Pricing / ELMP deck (2024-12-19), an ERSC deck (2025-07-29, read for the ER25-579 effective date and cited by no row) and the November 2024 Updated Shortage Pricing White Paper. Eighteen rows (in `demand_curves.csv`, `fast_start.csv` and `reserves.csv`) take their values from those decks and the white paper, or name them in their notes; the ORDC breakpoint table (`ordc.market_wide.curve`) is read from the Go-Live deck, the tariff's own table not having been read. None of those copies is kept, and no value in the tables is taken from a MISO data file. The data readers' layouts are taken only from the Readers' Guides named in section 5, or from a column mapping the user writes for their own files (`src/chatlmp_miso/data/mapped.py`); nothing in the package or its test files is derived from MISO data files obtained by those downloads. Re-reading these documents from copies a person saves by hand is open item 10.

## 1. Tariff (controls over the manuals)

| Document | Version used | Effective | URL | How read |
|---|---|---|---|---|
| MISO Open Access Transmission, Energy and Operating Reserve Markets Tariff, Module A (definitions: 1.F Fast Start Resource, 1.V VOLL) | 1.V v47.0.0 after ER25-579; 1.F v60/64 per a redline | 1.V from 2025-09-30 | https://www.misoenergy.org/legal/rules-manuals-and-agreements/tariff/ | FERC order eTariff records and a stakeholder redline; not read directly |
| Module C (39.1.1, 39.2.2, 39.2.4, 39.2.5, 39.2.9, 39.2.10, 40.2.15, 40.2.17, 40.2.20) | 39.2.10 v45.0.0; 40.2.15 v48.0.0; 40.2.17 v57.0.0; 40.2.20 v51.0.0; 39.2.5 v56/57 | 2025-09-30 for the ER25-579 sections | same | FERC order eTariff records; 39.2.5.f from a 2025-09 redline |
| Module D (64.1.1 v59.0.0, 64.2.1 v45.0.0, 64.2.2 v31.0.0) | as cited | not dated here | same | named in the ER25-579 order; thresholds read in BPM-009 |
| Schedule 28 (operating reserve, Reg, Reg+Spin, STR and ramp demand curves; VOLL) | v45.0.0 (prior v44.0.0) | 2025-09-30 | same | FERC order. The primary citation of the ORDC (Part III, docket ER25-579) and STR and Up Ramp (Part IV, docket ER22-2891) curve rows; their breakpoints were read from MISO decks (section 4, secondary), and the tariff tables themselves were not read (open items 1 and 2) |
| Schedule 28A (transmission constraint demand curves); 28B (RDT sub-regional constraint); 28C (post-reserve-deployment constraints); 29A (fast-start price setting, Emergency Offer Floors); 30 (EDR) | 28A v32.0.0 in 2019; others not versioned here | see `penalties.csv` | same | not read; values come from 2015 slides, the monitor and BPM text |

## 2. Business practice manuals (all public)

| Manual | Version | Effective | Use |
|---|---|---|---|
| BPM-002 Energy and Operating Reserve Markets, with Attachments A-D | r26 | 2025-09-30 | Main source of rows. Revision note: "updates for VOLL and UDE; retires Temperature Sensitive Max Limits." Annual reviews land on 30 September (r24 2023, r25 2024, r26 2025). No r27 existed on 2026-11-07; one may follow in the next annual review. |
| BPM-002 (main text, Att. B, Att. D) | r25 | 2024-09-30 | Read in full for the pre-reform ORDC and checked line by line against r26 for the values marked "same in r25". Section 10 (tuning parameters: response times, per-resource reserve caps) and 3.2.1/3.4.2 were checked against r26 for the rows added with the `Market` definition. |
| BPM-005 Market Settlements | r29 | 2026-07-12 | Make-whole products |
| MS-OP-029 Market Settlements 5 Minute Calculation Guide | r59 | 2026-07-01 | Settlement intervals, virtual unwind |
| BPM-009 Market Monitoring and Mitigation | r25 | 2026-07-09 | Mitigation thresholds |
| BPM-010 Network and Commercial Models | r22 | 2026-03-31 | Hubs, pricing node types |

All manuals: https://www.misoenergy.org/legal/rules-manuals-and-agreements/business-practice-manuals/

When a manual and the tariff disagree, the tariff wins. Known stale manual text: BPM-002 Att. B 7.1.2 and Att. D 6 still describe offline fast-start price setting (suspended since October 2021; see `fast_start.offline.price_setting`), and r25 section 5.2.1.1 lists a $200 ORDC step at 96-100% that MISO removed in December 2021 (ER21-2797; the tables hold no such step, see `ordc.legacy.step1100_price`).

## 3. FERC orders (non-MISO host; public)

| Docket | Citation and date | What it settles | URL |
|---|---|---|---|
| ER25-579-000 | 191 FERC ¶ 61,019, issued 2025-04-04, effective 2025-09-30 (accession 20250404-3062) | Pricing VOLL $10,000 and System VOLL $35,000, new ORDC, circuit breakers, EDR cap, removal of the $2,000 DA bid cap; prior state ($3,500 VOLL, $1,100/$2,100 ORDC) | https://elibrary.ferc.gov/eLibrary/filelist?accession_number=20250404-3062 (read from a saved copy) |
| ER20-42-000 | 170 FERC ¶ 61,075, issued 2020-01-31, effective 2021-12-07 | 30-minute Short-Term Reserve; original $100 and $60 penalty prices; RDT limits and 30-minute restore rule (footnote 9) | https://www.ferc.gov/sites/default/files/2020-05/20200131171355-ER20-42-000.pdf |
| ER16-56-000 | 154 FERC ¶ 61,023, issued 2016-01-21, effective 2016-02-01 | Removal of the hurdle rate; implementation date of the SPP-MISO-TVA settlement | https://www.ferc.gov/sites/default/files/2020-05/E-5_94.pdf |
| ER14-1174-000 et al. | 154 FERC ¶ 61,021, issued 2016-01-21 | Settlement limits of 3,000 MW (Midwest to South) and 2,500 MW (South to Midwest), footnote 2 | https://www.ferc.gov/sites/default/files/2020-05/E-3_80.pdf |
| ER18-2397-002 | 167 FERC ¶ 61,257, issued 2019-06-21, effective 2019-07-01 | Order 844 compliance: Schedule 28A section 3.3 notice of temporary penalty-factor changes | search at https://elibrary.ferc.gov/eLibrary/search (saved copy read) |
| ER12-668 | 140 FERC ¶ 61,067 (2012), cited by a FERC staff paper | Original ELMP with a 10-minute fast-start definition | not retrieved |
| ER22-2891 | (2022) | Up Ramp and STR demand-curve enhancement (live 2022-11-29 per BPM-002 r24 history) | not retrieved; the order text and Schedule 28 Part IV steps are an open item |
| ER24-1191 | accepted 2024-05-31 (not checked against the order) | Forced-Off Asset rules | not retrieved |

Source checks found no FERC docket for the 2021 offline-fast-start suspension (a search snippet cites a letter order of 2021-10-29), for the 60-minute fast-start definition (2017-05-01), or for the Emergency Pricing Enhancement (ER21-700 per snippets). Those dates are marked medium or low.

## 4. Market monitor and stakeholder material

| Document | Date | URL | Used for |
|---|---|---|---|
| Potomac Economics, 2025 State of the Market Report for the MISO Electricity Markets | June 2026 | https://www.potomaceconomics.com/wp-content/uploads/2026/07/2025-State-of-the-Market-Report.pdf | RDT demand curve ($40 / $500 from 102%), RPE $200, default RDT derate (90-92%), the 2025-09-16 TCDC override ($8,000), the PJM common interface |
| Potomac Economics 2021 and 2022 State of the Market reports | 2022, 2023 | not retrieved | Reported by source checks: offline ELMP suspended October 2021; STR multi-step curve (top step $500) in November 2022; $100 earlier |
| MISO slides, FERC technical conference (Welch, congestion management) | 2015-06-22 | https://www.ferc.gov/sites/default/files/2020-08/M3-2-WELCH.pdf | 2015 TCDC tables (latest public values found) |
| MISO slides, FERC technical conference (Wang, price enhancements) | 2015-06-22 | https://www.ferc.gov/sites/default/files/2020-08/M2-2-WANG.pdf | ELMP go-live 2015-03-01 |
| MISO shortage pricing update to the PJM RCSTF | 2024-11-13 | https://www.pjm.com/-/media/DotCom/committees-groups/task-forces/rcstf/2024/20241113/20241113-item-04---miso-shortage-pricing-update-to-pjm-rcstf.pdf | Up Ramp and STR curve values (chart readings) |
| MISO Market Subcommittee: Shortage Pricing Go-Live Update | 2025-08-21 | https://www.misoenergy.org/ (direct file URL not recorded) | ORDC breakpoint table, circuit breakers, 2025-09-30 go-live |
| MISO Market Subcommittee: MSC-2026-1 Up Ramp Capability demand curve | 2026-02-19 | same | Reserve requirements as of February 2026; Up Ramp curve range; proposed increases (no filing found) |
| MISO Updated Shortage Pricing White Paper | November 2024 | same | Reserve requirements, offer caps |
| MISO deck, Fast Start Pricing / ELMP at MISO | 2024-12-19 | same | Offline fast-start pricing turned off; ELMP phases and dates |
| Day-Ahead Cleared Offers Readers' Guide | v3.5, 2022-12-05 | cited by its title (no URL recorded) | Masked-offer fields and three-month lag (`access.csv`) |
| DA and RT Binding Sub-Regional Power Balance Constraints Report Readers' Guides | v3.0 and v3.1, 2016-01-25 | cited by their titles (no URL recorded) | RDT constraint names (`interchange.csv`) |
| MISO website Terms of Use | read 2026-11-07 (no revision date shown) | https://www.misoenergy.org/meet-miso/legal-and-privacy/ | Terms in `access.csv` |

## 5. Readers' Guides behind the data readers

Each reader in `src/chatlmp_miso/data/` reads only what its guide's report layout and column definitions show, and cites the guide in its module docstring. The guides are cited by their own titles; no URL is recorded for them here. No other MISO report has a reader of its own: those are read only through a column mapping the user writes (`src/chatlmp_miso/data/mapped.py`). The file-name patterns the import files by (`src/chatlmp_miso/files.py`) are the names MISO gives its reports for download; three guides state theirs (the scheduled-flow, supplemental and load reports), and the rest are the names MISO's report listing gives. The checks of each reader against its guide were made on copies of the guides first obtained by an automated download, which are no longer kept (open item 10).

| Readers' Guide (its own title) | Version, date | Reports read (`files.PATTERNS` keys) |
|---|---|---|
| MISO Pricing Reports Readers' Guide | 3.0, 2015; 3.1, 2016-03-23 (section 4.4, Report Layout) | `da_exante_lmp`, `da_expost_lmp`, `rt_lmp`; `da_exante_asm_mcp`, `da_expost_asm_mcp`, `rt_asm_mcp` |
| Day-Ahead Binding Constraints and Day-Ahead Binding Constraints Overrides Report Readers' Guide | 3.3, 2014-05-02 | `da_bc` |
| Real-Time Binding Constraints and Real-Time Binding Constraints Overrides Report Readers' Guide | 3.3, 2014-05-02 | `rt_bc`, `rt_bc_override` |
| Binding Constraints Supplemental File Readers' Guide | 3.2, 2014-07-03 | `da_bcsf` |
| DA Binding Sub-Regional Power Balance Constraints Report Readers' Guide; RT Binding Sub-Regional Power Balance Constraints Report Readers' Guide | 3.0 and 3.1, 2016-01-25 | `da_pbc`, `rt_pbc` |
| Real-Time Intraregional Scheduled Flow Report Readers' Guide | 3.0, 2015-03-11 | `rt_irsf` |
| Daily Forecast and Actual Load Report by Local Resource Zone Readers' Guide | 3.1, 2015-01-15 | `df_al` |
| Next Day Net Scheduled Interchange (NSI) Report Readers' Guide | 1.0, 2021-03-21 | `sr_nd_is` |

## 6. Open items

Rows tagged `open:` in their note are the items below. None blocks the tables: each row carries the matching confidence.

1. **ORDC.** The effective Schedule 28 Part III table and whether MISO updated it in 2026 (annual review planned); the exact end day of the $200 step (December 2021, ER21-2797; Schedule 28 v44 is not saved) and so the top edge of the $1,100 step (`ordc.market_wide.curve`, `ordc.legacy.*`).
2. **Up Ramp and STR curves.** Schedule 28 Part IV steps and docket ER22-2891; Schedule 28C values (`up_ramp.demand_curve.*`, `str.*`).
3. **Transmission penalties.** Current Schedule 28A steps (only 2015 values found), Schedule 28B text, any extension of the SPP-MISO-TVA settlement beyond its original term (`tcdc.*`, `rdt.*`).
4. **Offline fast-start pricing.** The effective Module A 1.F and Schedule 29A text and the exact suspension date (`fast_start.offline.*`). FERC eTariff or eLibrary settles it; the live MISO tariff page needs a browser.
5. **Monthly regulation price, reserve zone count, hourly requirement series.** Posted on MISO pages; collect by hand (`regulating.demand_curve.monthly_price`, `reserve.zone.count`, `reserve.*.requirement_mw`).
6. **Masked offers and bids.** The reports' file names and whether a cleared-MW column exists (`data.*`).
7. **PJM interface weights and the PJM-MISO CTS tariff text** (`interface.pjm.*`, `cts.pjm.available`); **Forced-Off Asset effective date** (`settlement.virtual.forced_off_asset_adjustment`).
8. **Formulation changes.** MISO's multi-year Market System Enhancement replaces the clearing software; no date found. BPM-002 may move to r27 in the 2026 annual review. Re-check the version, VOLL, ORDC and requirement rows at each release.
9. **Rules before 2024-09-30.** Most rule rows start at BPM-002 r25, so the `Market` cannot be built for 2023-01-01 to 2024-09-29. Rows from BPM-002 r23 (in force before 2023-09-30) and r24 (from 2023-09-30) would open it (params/KEYS.md, "Gaps found by the Market definition").
10. **Copies saved by hand.** Every MISO-authored document above was read from a copy first obtained by an automated download (see "How the copies were obtained"), and those copies are no longer kept. Still to do: a person saves the cited Readers' Guides, manuals, decks and white paper by hand, re-checks each reader's docstring and each deck-sourced row against them (or reads the Schedule 28 Part III and Part IV tables from FERC eTariff instead of the decks), and records the dates here. Until then the readers' layouts (a check against the guide is on record for two header strings only: `RDT_SO_MW (South_North)` and `INTRAREGIONAL_SCHEDULED_FLOW`), and the 135 rows citing BPM-002, BPM-005, BPM-009, BPM-010 or MS-OP-029, rest on those earlier readings.
