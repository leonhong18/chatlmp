# Governing documents and sources

> The parameter tables restate and quote the IESO documents below. That IESO content is not licensed under this
> package's Apache-2.0 licence: IESO grants "a limited, non-exclusive, non-sublicensable, non-transferrable licence to
> use and reproduce the Content", provided its notice is included. Copyright © 2004-2026 Independent Electricity System
> Operator, all rights reserved. This information is subject to the Terms of Use set out in the IESO’s website
> (www.ieso.ca)

Every row in `params/*.csv` cites one of these. Versions are the issue stated on the document's cover; the issue date is taken as the date the issue took effect unless a row's note says otherwise. Rule and manual PDFs sit in the IESO Renewed Market Rules & Manuals Library (https://www.ieso.ca/en/Sector-Participants/Market-Operations/Renewed-Market-Rules-and-Manuals-Library). All sources are public and need no login.

Current as of 2026-11-08. The consolidated Market Rules were updated 2026-10-30. When any document below is reissued, re-read the sections cited in the rows (the `section` column) and add a new dated row instead of editing the old one.

## Rules, manuals and IESO publications

| Document | Version | What it supplies | URL |
|---|---|---|---|
| IESO Renewed Market Rules, Chapter 7 Appendices (App. 7.5 DAM, 7.5A PD, 7.6 RT) | Issue 3.0, 2026-04-01 | The full optimization formulation: sets, parameters (s.4.3), pricing formulas (s.23), reference bus, mitigation thresholds. App. 7.5 DAM, 7.5A pre-dispatch, 7.6 real time. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-rules/ieso-mr-chapter0-7-appx.pdf |
| IESO Renewed Market Rules, Chapter 7 System Operations and Physical Markets | Issue 3.0, 2025-12-03 | Offer rules, price bounds authority, intertie model, shadow-price publication lag, administrative pricing. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-rules/ieso-mr-chapter0-7.pdf |
| IESO Renewed Market Rules, Chapter 9 Settlements and Billing | Issue 6.0, 2026-10-30 | Settlement of load (OZP + LFDA), virtuals, DAM make-whole. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-rules/ieso-mr-chapter0-9.pdf |
| IESO Renewed Market Rules, Chapter 5 Power System Reliability | Issue 3.0, 2026-09-09 | Reserve sizing rules (s.4.5). | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-rules/ieso-mr-chapter0-5.pdf |
| IESO Renewed Market Rules, Chapter 11 Definitions | Issue 3.0, 2026-09-09 | Definitions: dispatch day/hour in EST, MMCP, MORP. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-rules/ieso-mr-chapter0-11.pdf |
| IESO Market Manual 4.1 Submitting Dispatch Data in the Physical Markets | Issue 6.0, 2026-09-09 | Offer floors for nuclear, solar and wind; virtual transaction zones (App. E). | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-operations/ieso-mo-submission-dispatch-data-pm.pdf |
| IESO Market Manual 4.2 Operation of the Day-Ahead Market | Issue 5.0, 2026-06-16 | DAM timeline, demand forecast areas, reserve flexibility. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-operations/ieso-mo-operation-dam.pdf |
| IESO Market Manual 4.3 Operation of the Real-Time Market | Issue 5.0, 2026-07-14 | Penalty curves (App. A, Tables A-1 to A-3), settlement floor price (App. C). | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-operations/ieso-mo-operation-rtm.pdf |
| IESO Market Manual 4.4 Transmission Rights Auction | Issue 3.0, 2025-12-03 | What transmission rights hedge. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-operations/ieso-mo-transmission-rights-auction.pdf |
| IESO Market Manual 14.1 Market Power Mitigation Procedures | Issue 3.0, 2025-12-03 | Mitigation procedures (read; thresholds are in the Market Rules appendix). | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-power-mitigation/ieso-mpm-market-power-mitigation-procedures.pdf |
| IESO Market Manual 14.2 Reference Level and Reference Quantity Procedures | Issue 7.0, 2026-09-09 | Reference level procedures; reference levels themselves are confidential. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-power-mitigation/ieso-mpm-reference-level-and-reference-quantity-procedures.pdf |
| IESO Market Manual 2.14 Information Confidentiality Catalogue | Issue 2.0, 2025-12-03 | Confidentiality catalogue: dispatch data is confidential. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/market-administration/ieso-ma-information-confidentiality-catalogue.pdf |
| IESO Market Manual 5.5 IESO-Administered Markets Settlement Amounts | Issue 6.0, 2026-09-09 | Settlement amounts; s.2.18 the Real-Time Intertie Offer Guarantee (RT_IOG), Table 2-28. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/settlements/ieso-se-admin-markets-settlement-amounts.pdf |
| IESO Charge Types and Equations | Issue 8.0, 2026-09-09 | Charge types (a document of its own, separate from Market Manual 5.5); confirms MMCP of C$2000, charge type 1927 (the real-time intertie offer guarantee) and the intertie offer guarantee reports. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/Renewed-Market-Rules-and-Manuals/market-manuals/settlements/ieso-se-charge-types-and-equations.pdf |
| IESO Market Renewal Program Launch FAQs | as published 2025 (read 2026-11-07) | Cutover from the legacy market, failed DAM trade dates. | https://ieso.ca/-/media/Files/IESO/Document-Library/market-renewal/MRP-Launch-FAQs.pdf |
| IESO news: Transition to Renewed Market Successfully Completed | 2025-05-08 | Transition completion date. | https://ieso.ca/Sector-Participants/IESO-News/2025/05/Transition-to-Renewed-Market-Successfully-Completed |
| IESO Renewed Market Update: Market Performance and Common Questions | 2025-11-26 | IESO update: defect in the Ontario Demand input and the 38 administered intervals. | https://ieso.ca/-/media/Files/IESO/Document-Library/engage/renewed-market/rmo-20251126-presentation-renewed-market-update.pdf |
| IESO Prices in Ontario's Electricity Markets (training) | February 2026 | IESO training: OZP, LFDA, OEMP; s.4.2 the NISL's normal setting; s.6.3 the maximum operating reserve price. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/training/Prices-in-Ontarios-Electricity-Markets.pdf |
| IESO Global Adjustment page | read 2026-11-07 | Global Adjustment description. | https://ieso.ca/Power-Data/Price-Overview/Global-Adjustment |
| IESO Terms of Use | Last Updated 2022-07-25 (re-read 2026-11-08 and 2026-11-30) | Terms of use and attribution notice; the notice's year range read 2004-2026 on 2026-11-30. | https://www.ieso.ca/en/Terms-of-Use |
| IESO Market and Planning Data Engagement presentation | 2024-03-21 | IESO statement that offers and bids are not published. | https://www.ieso.ca/-/media/Files/IESO/Document-Library/engage/impd/MPDE-20240321-presentation.pdf |
| IESO Proposed Market Rule Amendments list (MR-00484, MR-00490) | read 2026-11-07 | Market rule amendment list (MR-00490). | https://ieso.ca/Sector-Participants/Change-Management/Proposed-Market-Rule-Amendments |
| IESO 2025 Annual Planning Outlook: Ontario Transmission Interfaces and Interties Overview | April 2025 | Interface and intertie descriptions (planning outlook). | https://ieso.ca/-/media/Files/IESO/Document-Library/planning-forecasts/apo/2025/Ontario-Transmission-Interfaces-and-Interties-Overview.pdf |

## OEB Market Surveillance Panel (secondary, used to corroborate)

| Document | Version | What it supplies | URL |
|---|---|---|---|
| OEB Market Surveillance Panel, The Market Surveillance Panel in the Renewed IESO-Administered Markets | 2025-08-27 | OEB Market Surveillance Panel framework report; confirms the single-schedule design and penalty values. | https://www.oeb.ca/sites/default/files/MSP%20Market%20Renewal%20Report%20-%20Aug%2027%202025%201040.pdf |
| OEB Market Surveillance Panel, Locational Pricing in the Renewed Markets | July 2026 (posted 2026-08-07) | OEB Market Surveillance Panel locational pricing report; Table 5 confirms penalties in Market Manual 4.3 Issue 4 (Dec 2025). | https://www.oeb.ca/sites/default/files/MSP%20-%20Locational%20Pricing%20Report.pdf |

## The network check's yardstick (not IESO content)

| Document | Edition | What it supplies | URL |
|---|---|---|---|
| Hydro One Limited, Management's Discussion and Analysis for the years ended December 31, 2023 and 2022 | year-end 2023, information as of February 12, 2024 | One published figure, "Transmission lines spanning the province (circuit-kilometres)": 29,906 (2023). It is the official circuit-km total the shared verifier's N2 check compares the IESO network case with (`verification.json`). It counts Hydro One's lines only, not other Ontario transmitters'. Hydro One's own terms of use were not read. | https://www.hydroone.com/investorrelations/Reports/2023%20YE%20HOL%20MDA.pdf |

## Report files

No row cites a report file. The report formats the readers parse (file names, column names, fixed row labels) are code
(`reports.py`, `data/`); no value published in a report file is in the tables.

## Read for context, not cited

- Market Manual 5.5 Settlements Process (Issue 3.0, 2025-12-03).
- Market Rules Chapters 3 and 8 (Issue 3.0, 2025-12-03) and the Controlled Grid Operating Policies (2026-09-09).
- Open question: the outcome of the OEB review EB-2024-0331 of the Market Renewal 'Final Alignment' rules is not found.

## Not used

- CODERS (University of Victoria) needs a registered key and is non-commercial: not used.
- The IESO Reports API (credentialed, confidential participant reports): off limits.
- Hydro One and OEB leave-to-construct filings: impedance exhibits not opened.
