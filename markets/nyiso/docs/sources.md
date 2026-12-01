# NYISO governing documents

Every document here is public and reachable without a login, key or registration. Versions and effective dates are those read on 2026-11-07. NYISO's eTariff viewer does not label which file is current, so each entry gives the footer date printed on the pages. Dates in `src/chatlmp_nyiso/params/*.csv` use these footers.

Anything behind Market Access, anything marked CEII (Gold Book Table VI-1, TCC model data, power-flow cases) and anything needing a certificate is out of scope and never requested.

## Tariff (Market Administration and Control Area Services Tariff, MST)

Base URL for every section file: `https://nyisoviewer.etariff.biz/viewerdoclibrary/MasterTariffs/9TariffSections/`. The directory listing is open and shows every historical version.

| Section | Topic | Version read | Effective | File |
|---|---|---|---|---|
| 17.1 (Attachment B) | LBMP formula, shortage cost, proxy buses, fast-start pricing, DAM passes | current | 2026-09-16, ER26-2567-002 | `MST 17.1 FID5470 clean_39229.pdf` |
| 17.1 | same | prior | 2025-10-31, ER26-1265-000 | `MST 17.1 FID5396 clean_38512.pdf` |
| 17.1 | DAM fast-start scheduling | | 2025-03-18, ER24-1655 | `MST 17.1 FID5310 clean eff20250318_37292.pdf` |
| 17.1 | six-step shortage curve, Identified Facilities | | 2023-11-14, ER23-1863-000 (redline) | `MST 17.1 FID5045 redline_34431.pdf` |
| 17.1 | legacy two-step shortage curve | | 2017-06-20 / 2018-11-21 / 2021-06-08 | `FID1271`, `FID1424`, `FID1779` |
| 15.4 (Rate Schedule 4) | Operating reserves and demand curves | current | 2026-09-16, ER25-2382-002 | `MST 15.4 FID5468 FID5469 clean_Manual Edit_39236.pdf` |
| 15.4 | pre-uncertainty-reserve curves | prior | 2025-10-31, ER26-1265-000 | `MST 15.4 FID5396 clean_38511.pdf` |
| 15.4 | curves after the 2021-07-13 revision | | 2021-12-15, ER22-418-001 (values from 2021-07-13, ER21-1018-002) | `MST 15.4 FID1855 clean_28832.pdf` |
| 15.4 | curves before 2021-07-13 | | 2021-06-17, ER21-625-003 | `MST 15.4 FID1787 clean_27949.pdf` |
| 15.3 (Rate Schedule 3) | Regulation demand curve | current / earliest read | 2026-09-16 / 2016-12-13 | `FID5468` / `FID1207` |
| 21 (Attachment F) | Bid caps and floors | | 2018-12-19, ER17-1561-003 | `MST 21 FID1445 clean_23071.pdf` |
| 23.3 (Attachment H) | Mitigation thresholds | | 2024-04-16, ER19-2276-006 | `MST 23.3 FID5164 clean_35233.pdf` |
| 23.7 (Attachment H) | Reference levels above $1,000 | | 2020-08-26, ER20-1696-001 | `MST 23.7 FID1645 clean_26187.pdf` |
| 6 | Confidentiality; bid disclosure (6.3) | | 2010-06-30 | `MST 6 CONFIDENTIALITY_9168.pdf` |
| 2.18 | Reference Bus definition (Marcy 345 kV) | | 2025-10-31 | `MST 2.18 FID5396 clean_38503.pdf` |
| 4.4, 4.5 | RTC/RTD schedules and the proxy-bus table (4.4.4); real-time settlement | | 2026-09-16 / 2025-10-31 | `MST 4.4 FID5470 clean_39228.pdf`, `MST 4.5 FID5396 clean_38508.pdf` |

## Manuals and postings (nyiso.com)

| Document | Version | Effective | URL |
|---|---|---|---|
| Manual 2 Ancillary Services (M-2) | 11.1 (11.0 was the substantive revision) | 2026-09-29 (11.0: 2026-07-31) | https://www.nyiso.com/documents/20142/2923301/ancserv.pdf |
| Manual 11 Day-Ahead Scheduling (M-11) | 10.1 | 2026-09-03 | https://www.nyiso.com/documents/20142/2923301/dayahd_schd_mnl.pdf/0024bc71-4dd9-fa80-a816-f9f3e26ea53a |
| Manual 12 Transmission and Dispatching Operations (M-12) | 11.0 | 2026-07-31 | https://www.nyiso.com/documents/20142/2923301/trans_disp.pdf |
| Manual 14 Accounting and Billing (M-14) | 8.0 | 2026-07-01 | https://www.nyiso.com/documents/20142/2923231/acctbillmnl.pdf |
| Market Participants User's Guide | 18.0 | 2026-09-18 | https://www.nyiso.com/documents/20142/3625950/mpug.pdf/c6ca83ca-ee6b-e507-4580-0bf76cd1da1b |
| Locational Reserve Requirements | undated posting | read 2026-11-07 | https://www.nyiso.com/documents/20142/3694424/Locational-Reserves-Requirements.pdf |
| 3 Month Bid Data Release Description | V1 | 2011-07-18 | https://mis.nyiso.com/public/postings/NYISO%203%20Month%20Bid%20Data%20Release%20Description_V1.pdf |
| Legal Notice | | read 2026-11-07 | https://www.nyiso.com/legal-notice |

## Regulatory orders and notices used for dates

| Item | What it settles | URL |
|---|---|---|
| FERC letter order ER20-659-001, 2021-01-29 | Real-time fast-start pricing effective 2020-12-15 | https://nyisoviewer.etariff.biz/ViewerDocLibrary/FercOrders/20210129%20Ordr%20Accpt%20Fst%20Strt%20Eff%20Dte%20ER20-659-001_27000.pdf |
| NYISO notice of effective date, ER24-1655, 2025-03-04 | Day-ahead fast-start scheduling effective 2025-03-18 | https://nyisoviewer.etariff.biz/viewerdoclibrary/Filing/Filing5283/Attachments/20250304_NYISONtcEffctvDate_FstStrtRsrcs.pdf |
| FERC letter order ER14-2236-001, 2014-11-21 | CTS with PJM effective 2014-11-04 | https://nyisoviewer.etariff.biz/ViewerDocLibrary/FercOrders/2014_11_21_FERC_Ordr_Accptng_Effctv_Dt_Ntfctn_11486.htm |
| NYISO compliance filing, 2015-12-01 | CTS with ISO-NE targeted for market day 2015-12-15 | https://nyisoviewer.etariff.biz/ViewerDocLibrary/FercDockets/20151201_NYISO_Cmplnc_EffctvDt_CTSwISONE_13746.htm |
| FERC order ER25-1998-000, 2025-07-02 | Accepts the Uncertainty Reserve Requirements; effective date by later notice | https://nyisoviewer.etariff.biz/ViewerDocLibrary/FercOrders/20250702-3042_ER25-1998-000_37303.htm |
| Federal Register public-inspection notice 2026-17320 | NYISO notices dated 2026-08-19: uncertainty reserves and duct-firing changes effective 2026-09-02 | https://public-inspection.federalregister.gov/2026-17320.pdf |

## Public data hosts

This package fetches nothing. These are where you download NYISO's public files yourself before filing them with
`chatlmp nyiso import --files <folder>`.

| Host | What is there | Notes |
|---|---|---|
| https://mis.nyiso.com/public/ | Daily CSVs and monthly zips back to 1999-11; masked bid files | No login or key. The list pages link about the last ten daily files; older days are in the monthly zips. |
| https://oasis-postings.prod.nysdi.com/ | NYISO's newer host during its 2026 migration | Daily files named `<name>-<YYYYMMDD>.csv`. |

Terms: the Legal Notice grants no licence in the site's form or content and bars republishing images or video as stand-alone files; it says nothing specific about the data files, and no separate terms-of-use page was reachable when checked. So each user downloads the files and analyses them on their own machine; no NYISO file is bundled with or republished by this package.

## The network

NYISO's slice of the rebuilt network is not a NYISO model. The committed `verification.json` measures NYISO on a copy
of the Eastern network at one hour, against the NYISO Gold Book 2026 (Table VI-2) among other checks, and labels it not
matched (N1, N2, S1, S2 and S3 fail; `docs/markets/nyiso.md` gives every figure). Most 138 kV circuits in New York City and Long Island are
underground cables OpenStreetMap maps poorly, so 138 kV there falls well short of the Gold Book. Phase shifters are not
modelled, and AC does not converge yet. The network is neither matched nor verified.

## Known gaps in these sources

- The list of facilities with non-standard constraint reliability margins (posted by NYISO) was not found.
- Hourly reserve targets and the hourly uncertainty-reserve MW are not located in a public product.
- Load-bus weights behind the zonal prices are not published.
- The Locational Reserve Requirements posting is undated, so those values carry a first-read date rather than a start date.
- Reserve demand curves before 2019-06-26 and the transmission shortage curve before 2017-06-20 were not traced.
