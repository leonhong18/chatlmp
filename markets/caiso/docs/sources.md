# CAISO governing documents and sources

Every row in `src/chatlmp_caiso/params/*.csv` cites one of the documents below by name, version, section and URL. This page lists them with the version actually read, the date it took effect or was posted, and what was and was not checked. Reading date for everything here: **2026-11-07**.

All documents are public on caiso.com or a CAISO-affiliated site and were read without a login, key or registration. Nothing from the CAISO Full Network Model, planning cases or any member-only portal was used. No OASIS data is in the package: the tables hold rules and file-layout facts, never prices, node lists or other values taken from OASIS files.

## 1. Tariff (Fifth Replacement Electronic Tariff)

The tariff page is <https://www.caiso.com/legal-regulatory/tariff>. The posted "as of" date is the version date.

| Section | Version in force when read | Used for | URL |
|---|---|---|---|
| 11 Settlements and Billing | as of 2026-07-22 | virtual-bid settlement (11.3), real-time settlement and hourly real-time LAP price (11.5) | <https://www.caiso.com/documents/section-11-california-iso-settlements-and-billing-as-of-jul-22-2026.pdf> |
| 27 CAISO Markets and Processes | as of 2026-05-01 | LMP components (27.1.1), scarcity reserve demand curves (27.1.2.3), trading hubs (27.3), SCUC horizons (27.4.1), scheduling and pricing parameters and the hard-cap regime (27.4.3), effectiveness thresholds (27.4.3.5) | <https://www.caiso.com/documents/section-27-california-iso-markets-and-processes-as-of-may-1-2026.pdf> |
| 29 Energy Imbalance Market (WEIM) | as of 2026-09-11 | GHG regulation and bid adders (29.32), GHG net export constraint (29.32.1) | <https://www.caiso.com/documents/section-29-energy-imbalance-market-as-of-sep-11-2026.pdf> |
| 30 Bid and Self-Schedule Submission | as of 2026-05-01 | cost verification above the soft cap (30.11), virtual bids (30.9) | <https://www.caiso.com/documents/section-30-bid-and-self-schedule-submission-in-california-iso-markets-as-of-may-1-2026.pdf> |
| 31 Day-Ahead Market | as of 2026-05-01 | MPM and IFM (31.2, 31.3), imbalance reserves (31.3.1.6), RUC (31.5) | <https://www.caiso.com/documents/section-31-day-ahead-market-as-of-may-1-2026.pdf> |
| 33 Extended Day-Ahead Market | as of 2026-09-11 | EDAM transfers (33.7.2), RSE (33.31), GHG (33.32), mitigation (33.39) | <https://www.caiso.com/documents/section-33-extended-day-ahead-market-as-of-sep-11-2026.pdf> |
| 34 Real-Time Market | as of 2026-05-01 | STUC, FMM, RTD, real-time MPM | <https://www.caiso.com/documents/section-34-real-time-market-as-of-may-1-2026.pdf> |
| 39 Market Power Mitigation Procedures | as of 2026-05-01 | bid caps and floors (39.6.1), DEBs (39.7.1), DCPA (39.7.2), default competitive paths (39.7.3), IR/RC default availability bids (39.7.4), bid adders (39.8) | <https://www.caiso.com/documents/section-39-market-power-mitigation-procedures-as-of-may-1-2026.pdf> |
| Appendix A Master Definition Supplement | as of 2026-05-29 | definitions of the caps, the DEB multiplier, the WEIM assistance surcharge | <https://www.caiso.com/documents/appendix-a-master-definition-supplement-as-of-may-29-2026.pdf> |
| Appendix C Locational Marginal Price | as of 2026-05-01 | LMP, loss, GHG, IR and RC price formulas and reference buses | <https://www.caiso.com/documents/appendix-c-locational-marginal-price-as-of-may-1-2026.pdf> |

**Version note.** Appendix A and Section 11 were first read at their 2026-05-01 versions and have since been re-posted (Appendix A 2026-05-29, Section 11 2026-07-22). The Appendix A definitions used here (soft cap, hard cap, minimum load cost hard cap, EIM assistance surcharge) and the Section 11 passages used here (11.3, 11.5.1, 11.5.2.2) were re-read in the new versions and agree.

## 2. Business practice manuals

BPM library: <https://bpmcm.caiso.com/Pages/BPMDetails.aspx?BPM=Market%20Operations> (the same page pattern serves each manual by name). The detail pages list the current clean and redline files but print no effective dates.

| Manual | Version read | Revised | Used for |
|---|---|---|---|
| BPM for Market Operations | V107 | 2026-09-29 | Market Parameter Values (penalty tables, DAME parameters, relaxation thresholds, effectiveness threshold, quadratic slack weight), AS requirements and cascading (4.2), losses (3.1.6), aggregate pricing (3.1.5), process timelines (2.3, 7.3) |
| BPM for Market Operations, Appendices | V64 | 2026-05-01 | Attachment N, flexible ramp and imbalance reserve requirement methods. The saved text is a redline mixing V62 and V64 wording; rows from it are `medium` |
| BPM for Market Instruments | V95 | | Default energy bid detail (Attachment D). Version confirmed on the library page; not read |
| BPM for Energy Imbalance Market | V37 | | WEIM price-discovery override (10.1.6). Version confirmed; not read |
| BPM for Extended Day-Ahead Market | V1 | | EDAM detail. Version confirmed; not read |
| BPM for Settlements and Billing | v30 | | Not read; version not re-confirmed |

Revision-history entries used as dated markers (all in the BPM Market Operations revision history; dates are the BPM revision dates, not necessarily market effective dates): PRR 1478 (V87, 2023-01-31, removal of the 50% spinning requirement), PRR 1473 (V89, 2023-04-06, flexible ramp deliverability), PRR 1552 (V62 of the appendices, 2024-04-09, regression window wording).

## 3. OASIS

The package never contacts OASIS or any CAISO API. You download the files yourself and add them with
`chatlmp caiso import` (`docs/guide/caiso.md`, "Getting data").

| Item | Detail |
|---|---|
| Site | <https://oasis.caiso.com>: download reports by hand, in CSV format, and keep each zip as OASIS names it |
| Interface Specification | v5.1.2 (Fall 2017, dated 2017-10-27) is the newest public version found. It describes the reports' names, columns and data items, which the readers follow; rows citing it point at the OASIS landing page because the PDF's exact public URL was not recorded |
| Terms | <https://www.caiso.com/privacy-terms-of-use>: the website Terms of Use (updated 2018-10-02) and the API Terms of Use (last updated 2019-08-22). The website terms allow no copying, reproducing or republishing of CAISO material "except (i) as authorized in these Terms of Use", and the next clause authorizes use: the materials "may be used by you provided that you keep intact all copyright, trademark and other proprietary notices and that you credit the California ISO". The API terms bar use of the API "for any other benchmarking or competitive purposes" |
| Chat LMP's reading | Chat LMP reads the clause against "benchmarking or competitive purposes" as it is written, a restriction on use of the CAISO API, which no code path of this package calls. E1 and E2 compare files a person downloads by hand from the OASIS web site, on that person's own machine, and Chat LMP publishes no comparison figure. This is Chat LMP's reading, not legal advice: whether a given use of yours falls under the clause is for you to judge under CAISO's terms |
| File layout | The readers follow the layouts the specification describes; the format facts they need (the hour-ending 25 label of the fall-back hour, the four LMP data items, decimals, error codes) are constants in the readers (`data/oasis.py`, `data/lmp.py`, `data/clock.py`), not table rows. The test fixtures are invented files in these layouts (`tests/fixtures/make_oasis.py`) |

## 4. Pages used for membership and status

| Page | Used for |
|---|---|
| <https://www.westernenergymarkets.com/western-energy-imbalance-market-weim/benefits> | WEIM entry month and year for each participant (printed as MM/YYYY; no day) |
| <https://www.westernenergymarkets.com/library/weim-participants> | Full participant names |
| <https://www.westernenergymarkets.com/news-notices/news-releases/extended-day-ahead-market-expanded-to-include-portland-general-electric> | PGE joining EDAM (release dated 2026-10-01); EDAM launch with PacifiCorp's two BAAs on May 1; planned 2027 and 2028 entrants |
| <https://stakeholdercenter.caiso.com/StakeholderInitiatives/Price-formation-enhancements> | Price Formation Enhancements status (phase 1 effective 2024-08-01; phase 2 ongoing) |
| <https://stakeholdercenter.caiso.com/StakeholderInitiatives/Extended-day-ahead-market> | EDAM activation 2026-05-01 |

## 5. Design status and pending changes

- EDAM and DAME were filed under FERC ER23-2686 (accepted in part 2023-12-20); the implementing amendment is ER26-1294 (filed 2026-02-06). Both went live 2026-05-01. PGE joined EDAM 2026-10-01. Washington's GHG regulation area takes effect 2027-01-01 (Tariff 29.32 and 33.32.1).
- **Price Formation Enhancements phase 2** (BAA-level market power mitigation and near-term scarcity pricing): still ongoing on 2026-11-07. The initiative page shows a meeting on 2026-11-30 and no Board decision, tariff amendment or FERC filing.
- **GHG net export constraint** (Tariff 29.32.1): in the tariff text; effective date not stated in any public CAISO document found.

## 6. Open items

| # | Item | Where it shows up | What would settle it |
|---|---|---|---|
| H1 | Values before 2026-05-01 were not collected: older tariff versions and BPM versions (V100 to V106) are not on the tariff page. `effective_from` is the earliest verified date | every `params/*.csv` | CAISO's posted tariff archive or FERC eLibrary filings; BPM redlines |
| H2 | Penalty rows from the BPM carry the V107 revision date (2026-09-29) unless a tariff section states the same value | `penalties.csv` | BPM V106 and earlier |
| H3 | WEIM entry day (month and year only are printed, so each row starts on the first of the month) | `footprint.csv` | CAISO FERC transition-period reports |
| H4 | BCHA membership and date | `footprint.csv` | CAISO participant list |
| H5 | Weighting rule of the per-BAA generation trading hubs | `aggregates.csv` | tariff Section 27 amendment or BPM 3.1.5 update |
| H6 | Price Formation Enhancements phase 2 outcome and effective date | `footprint.csv`, `demand_curves.csv` | Board decision and tariff filing |
| H7 | GHG net export constraint effective date; whether `MGHG` enters the hourly real-time LAP price | `ghg.csv`, `settlement.csv` | tariff Section 11.5.2.2 reading with BPM Settlements; Fall 2026 release notes |
| H8 | (Closed.) Mitigated-bid formula, found in Tariff 31.2.3.1; the numeric Competitive LMP Parameter was not read | `mitigation.csv` | read the parameter definition in Appendix A |
| H9 | Whether FMM/RTD MGHG history shows the same switch behaviour as DAM | `components.csv` | your own OASIS files |
| H10 | The spec PDF's public URL, and any newer OASIS specification | `data_access.csv` | CAISO's developer portal (it asks for registration, which the package does not need) |
| H11 | A legal read of CAISO's terms for commercial use or redistribution (not decided). Until there is one, the package fetches nothing and ships no OASIS data; `terms.use` holds CAISO's own terms | `data_access.csv` | counsel |
| H12 | BPM Settlements and Billing, EIM, EDAM and Market Instruments manuals not read in depth | various | read them |
| H13 | Constraint relaxation thresholds are published for only 12 BAAs and use 2020 frequency bias settings | `penalties.csv` | updated BPM table |
| H14 | Visibility of EDAM-BAA constraints (for example PACE) in public shadow-price reports | not a parameter | OASIS `PRC_CNSTR` and EDAM groups |
| H15 | (Closed.) The day-ahead GHG data item is `LMP_GHG_PRC` (OASIS Interface Specification v5.1.2) | `components.csv` | |
| H16 | (Closed.) Reliability capacity has no response window; `Product.response_min` may be None, so the placeholder rows are gone | `reserves.csv` | |

## 7. Items settled in the cited documents

| Item | Result | Where |
|---|---|---|
| Are AS requirements nested or cascaded? | **Cascaded**: Regulation Up → Spinning → Non-Spinning when optimal; imbalance reserves are outside the cascade; "Upward Sum" is the maximum upward capacity constraint (BPM 4.2.7, 4.2.8, 6.6.3) | `reserves.csv` |
| Flexible ramp demand-curve price limits | Up ceiling $247, down floor −$75 in the BPM Market Parameter Values table (BPM V107). Curve shape still not parameterised | `demand_curves.csv` |
| Are virtual bids public? | Yes, as a separate masked report `PUB_CB_BID`, posted at T+90 (OASIS spec v5.1.2) | `data_access.csv` |
| Constraint relaxation threshold values and formula | 12 BAA values and the BAAL-Low first-term formula, reproducing all 12 values | `penalties.csv` |
| Mitigated-bid formula | Mitigated to the higher of the default energy bid and the Competitive LMP plus the Competitive LMP Parameter (Tariff 31.2.3.1) | `mitigation.csv` |
| Regulation, operating-reserve and RSE tier numbers | Operating reserve: max of 3% load + 3% generation, PV list, load-forecast based, largest contingency; RSE de minimis max(10 MW, 1% of IR requirement) | `reserves.csv` |

## 8. Cross-check of the transcription

- All 70 penalty-table rows of `penalties.csv` (IFM, RUC, RTM) were compared programmatically with the saved BPM V107 text: every set of four (or two) numbers appears at the table row cited. The power-balance rows with two-sided values were checked by eye.
- The BAA constraint-relaxation threshold formula reproduces the 12 table values.
- Scarcity percentages and MW tiers were read in both the tariff (27.1.2.3.1 to 27.1.2.3.5) and the BPM exhibit 4-5. The BPM exhibit also prints a legacy $750 column; the tariff's 1,000 and 2,000 bases are used.
- An independent reader (a separate model run, given only the saved source texts) checked 147 checkable rows of ten files against their cited sections. 141 were confirmed outright; the rest had a wrong section, page or an overstated note. All were corrected after the findings were re-read in the source (for example STUC is Tariff 34.6, the Market Area is defined in Appendix A, and the mitigated-bid rule is in Tariff 31.2.3.1). Rows that state an OASIS file-layout fact cannot be checked against tariff or manual text.
