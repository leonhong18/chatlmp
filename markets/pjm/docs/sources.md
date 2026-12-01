# PJM governing documents and sources

Every row in `params/*.csv` cites one of these. Versions are as read on 2026-11-07. Only public, login-free documents were used. No API key, registration or CEII was used or requested. No copy of any of them is in this repository.

## Rules (what sets prices)

| Document | Version | Effective | Used for | URL |
|---|---|---|---|---|
| Manual 11, Energy & Ancillary Services Market Operations | Rev 137 | 2026-07-28 | Timeline (2.3.1), bid and offer limits (2.3.2, 2.3.6, 2.3.9), RT engines (2.5), LPC and fast-start pricing (2.7), shortage pricing (2.9), penalty factors (2.17), stability limits (2.18), interface prices (2.20), reserves (4.3, 4.4), DA price calculation (5.2.7), interchange and CTS (7) | https://www.pjm.com/-/media/DotCom/documents/manuals/m11.pdf |
| Manual 28, Operating Agreement Accounting | Rev 104 | 2026-03-01 | Loss de-ration factors (3.4), deviations (3) | https://www.pjm.com/-/media/DotCom/documents/manuals/m28.pdf |
| Manual 13, Emergency Operations | Rev 98 | 2026-06-24 | Reserve requirements under emergency procedures (2.2) | https://www.pjm.com/-/media/DotCom/documents/manuals/m13.pdf |
| Manual 15, Cost Development Guidelines | Rev 48 | 2026-07-15 | Pointer only (cost-based offers) | https://www.pjm.com/-/media/DotCom/documents/manuals/m15.pdf |
| Manual 3A, Energy Management System Model Updates | Rev 27 | 2026-03-04 | Pointer only (external modelling) | https://www.pjm.com/-/media/DotCom/documents/manuals/m03a.pdf |
| Operating Agreement, Schedule 1 (the Tariff's Attachment K-Appendix repeats it) | each page carries its own effective date and docket in the footer | see below | LMP definition and runs (2.5, 2.6, 2.6A), settlement data (3.1A), reserve penalty factors (3.2.3A), offer caps (1.10.1A), loss charges (5.4), penalty factors (5.6), mitigation (6.4) | https://www.pjm.com/directory/merged-tariffs/oa.pdf |
| PJM-MISO Joint Operating Agreement, Attachment 3 | Sec. 7 page eff 2020-02-18 (ER20-648-001); Sec. 9 page eff 2017-10-03 (ER17-934-001) | as stated | M2M shadow-price rule; PJM-MISO CTS start | https://www.pjm.com/directory/merged-tariffs/miso-joa.pdf |

OA Schedule 1 page stamps used in the CSVs:

| Section | Page effective | Docket |
|---|---|---|
| 1.10.1A (offer caps), 3.2.3A (reserve penalty factors) | 2026-10-01 | ER26-2446-000 |
| 2.5, 2.6 (LMP and runs) | 2023-06-01 | ER23-1431-000 |
| 2.6A (interface prices) | 2025-03-19 | ER25-962-000 |
| 3.1A (revenue data), 5.4 (loss charge) | 2018-04-01 | ER17-775-004 / -003 |
| 5.5 (distribution of transmission loss charges) | 2019-12-03 | ER19-469-002 |
| 5.6 (penalty factors) | 2023-06-01 | ER26-1099-000 |
| 6.4 (mitigation) | 2026-05-26 | ER26-527-001 |
| Definitions (extended reserve requirements) | 2026-04-01 | ER26-846-001 |

The 2026-10-01 stamp on 1.10.1A and 3.2.3A is the stamp on the tariff pages as posted on 2026-11-07. It is not evidence of when each rule began.

## Dated notices and orders

| Document | Date | Used for | URL |
|---|---|---|---|
| PJM Upcoming Changes: Increased Reserve Requirements | notice window 2026-01-08 to 2026-12-31 | 130% adder from 2023-05-19, 120% from 2026-01-09; primary = 1.5 x synchronized; 30-minute = max(3,000, gas contingency, primary) + 190 | https://www.pjm.com/markets-and-operations/etools/upcoming-changes |
| FERC order, PJM ER19-323-000 (166 FERC 61,015) | 2019-01-08 | Penalty factor defaults effective 2019-02-01: RT $2,000, M2M $1,000, DA $30,000 | https://www.pjm.com/pjmfiles/directory/etariff/FercOrders/3761/20190108-er19-323-000.pdf |
| PJM default TCPF change notices | 2022-11-11 to 2026-06-10 (ten notices) | DA dispatch-run cuts to $2,000 for named constraints | https://www.pjm.com/-/media/DotCom/markets-ops/energy/day-ahead/default-tcpf-change-2026.pdf |
| FERC order 180 FERC 61,135 (EL19-58 compliance) | 2022-09-01 | Reserve price formation, two-step curves kept | https://www.pjm.com/pjmfiles/directory/etariff/FercOrders/6452/20220901-el19-58-012.pdf |
| PJM Inside Lines, reserve price formation | 2022-10-03 | Go-live 2022-10-01 | https://insidelines.pjm.com/pjm-implements-reserve-price-formation-changes/ |
| PJM Inside Lines, five-minute settlements | 2018-04-03 | Go-live 2018-04-01 | https://insidelines.pjm.com/pjm-implements-significant-changes-to-the-market-settlements-system/ |
| PJM Inside Lines, fast-start pricing | 2021-09-02 | Go-live 2021-09-01 | https://insidelines.pjm.com/fast-start-pricing-implemented-sept-1/ |
| PJM ER19-2722 filing (fast-start compliance) | 2019-08-30 | Eligibility: one hour or less | https://www.pjm.com/directory/etariff/FercDockets/4192/20190830-er19-2722-000.pdf |
| PJM ER17-1567 filing (Order 831) | 2017-05-08 | $1,000 / $2,000 offer structure; the $2,000 price-setting limit as the rule then in force (s.I.A.1, n.5, n.7), tracing to the offer-cap filing effective 2015-12-14 | https://www.pjm.com/directory/etariff/FercDockets/2223/20170508-ER17-1567-000-PJM%20Order%20No.%20831.pdf |
| PJM MIC, Next Generation Energy Markets update | 2026-10-07 | nGEM day-ahead live 2025-10-23; RT parallel operations Q4 2028 | https://www.pjm.com/-/media/DotCom/committees-groups/committees/mic/2026/20261007/20261007-item-07---next-generation-energy-markets-update.pdf |
| PJM Effective Documents page | read 2026-11-07 | ER24-1772 regulation redesign dates; Order 2222 date | https://www.pjm.com/library/governing-documents/effective-documents |
| PJM MSS, Regulation Phase 2 settlement impacts | 2026-08-10 | "FERC approved Phase 2 go-live date of Dec 1, 2026" | https://www.pjm.com/-/media/DotCom/committees-groups/subcommittees/mss/2026/20260810/20260810-regulation-phase-2-settlement-impacts.pdf |
| PJM Energy Offer Verification page | read 2026-11-07 | Offer verification for offers above $1,000 effective 2018-04-12 | https://www.pjm.com/markets-and-operations/energy/energy-offer-verification.aspx |
| PJM MRC 2023-04-26 item 06c-1, Manual 11 revisions (TCPF) | 2023-04-26 | Effective date 2023-03-21 of the TCPF modification authority (not saved here) | https://pjm.com/-/media/committees-groups/committees/mrc/2023/20230426/20230426-item-06c---1-manual-11-revisions-tcpf---presentation.ashx |
| PJM MRC 2026-08-19 item 06a-1, RCSTF proposal summary | 2026-08-19 | Pending reserve curve steps ($2,100 synchronized, $50 DA scheduling) and the Members Committee vote date 2026-11-18 | https://www.pjm.com/-/media/DotCom/committees-groups/committees/mrc/2026/20260819/20260819-item-06a---1-pjm-rcstf-proposal-summary---presentation.pdf |
| FERC letter order, NYISO and PJM ER14-2236-001 | 2014-11-21 | PJM-NYISO CTS effective 2014-11-04 | https://nyisoviewer.etariff.biz/ViewerDocLibrary/FercOrders/2014_11_21_FERC_Ordr_Accptng_Effctv_Dt_Ntfctn_11486.htm |
| PJM MRC summarized voting report | 2026-09-24 | Reserve-certainty package failed (pending) | https://www.pjm.com/-/media/DotCom/committees-groups/committees/mrc/2026/20260924/20260924-mrc-summarized-voting-report.pdf |

## Independent Market Monitor

| Document | Used for | URL |
|---|---|---|
| IMM 2026 Q2 State of the Market, Section 10 | Reserve requirements and adder history; the adder does not apply to the MAD sub-zone (p.680) | https://www.monitoringanalytics.com/reports/PJM_State_of_the_Market/2026/2026q2-som-pjm-sec10.pdf |
| IMM 2025 State of the Market, Section 3 | Marginal losses in LMP from 2007-06-01; the DA pricing-run penalty of $2,000 from 2021-09-01 (p.202) | https://www.monitoringanalytics.com/reports/PJM_State_of_the_Market/2025/2025-som-pjm-sec3.pdf |
| IMM 2025 State of the Market, Section 11 | Marginal losses from 2007-06-01, reference, loss surplus | https://www.monitoringanalytics.com/reports/PJM_State_of_the_Market/2025/2025-som-pjm-sec11.pdf |
| IMM 2010 Technical Reference for PJM Markets | Loss penalty factor equations | https://www.monitoringanalytics.com/reports/Technical_References/docs/2010-som-pjm-technical-reference.pdf |

## Data access and model files (static, no login)

| File or page | Snapshot | URL |
|---|---|---|
| Data Miner 2 Acceptable Terms of Use | downloaded 2026-11-07 | https://www.pjm.com/-/media/DotCom/etools/edatafeed/data-license-agreement-edata-feed-data-miner-2.pdf |
| Data Miner 2 page, data availability page | read 2026-11-07 | https://www.pjm.com/markets-and-operations/etools/data-miner-2 and https://www.pjm.com/markets-and-operations/etools/data-miner-2/data-availability |
| Data Miner 2 API Guide (rev 2.10.2026), Historic Data Guide, Getting Started Guide | downloaded 2026-11-07 | https://www.pjm.com/-/media/DotCom/etools/data-miner-2/ |
| LMP Model Information page | read 2026-11-07 | https://www.pjm.com/markets-and-operations/energy/lmp-model-info |
| lmp-bus-model.xlsx | as of 2026-09-16 | https://www.pjm.com/-/media/DotCom/markets-ops/energy/lmp-model-info/lmp-bus-model-updates/lmp-bus-model.xlsx |
| lmp-hub-definitions.xlsx; lmp-aggregate-definitions.xlsx | updated 2026-09-16 | https://www.pjm.com/-/media/DotCom/markets-ops/energy/lmp-model-info/ |
| lmp-interface-definitions.xlsx | posted 2023-08-23 (check for a newer posting) | same directory |
| pjm-contingency-list.xml | regenerated by PJM; no row cites it (save a current copy) | same directory |

## What was verified, and what was not

Checked against the primary text on 2026-11-07:
- the reserve requirement multipliers and dates (PJM's own notice), the curve steps and caps (M11 4.3.3, 4.4.5), the offer caps (OA 1.10.1A, M11 2.3.9);
- the penalty factors and their 2019 start (FERC order text) and the dispatch/pricing split (OA 5.6.2, M11 2.17);
- the PJM-MISO CTS start (JOA Att. 3 Sec. 9) and the M2M shadow-price rule (JOA Att. 3 Sec. 7);
- the Regulation Phase 2 date (PJM's own August 2026 deck).

Not settled by a public primary source (carried at medium or low confidence, with the open item in the `note`):
- the real-time market-to-market penalty factor ($1,000 in the OA, $2,000 in Manual 11);
- whether any energy offer floor exists;
- the DA pricing-run penalty from 2021-09-01 to 2023-05-31: the market monitor's statement (IMM 2025 State of the Market, Section 3, p.202), not a tariff page of that time;
- the exact start of the $2,000 price-setting limit (2015-12-14 is the offer-cap filing date the ER17-1567 filing gives, not re-read here; offer verification began 2018-04-12) and of the 30-minute 3,000 MW floor and 190 MW increment (assumed to be the 2022 reform);
- the OA section for the marginal loss surplus, and whether the reference loss component is exactly zero;
- anything pending: the reserve-certainty package (Members Committee vote 2026-11-18; FERC filing planned December 2026), RT engine replacement (parallel operations Q4 2028).
