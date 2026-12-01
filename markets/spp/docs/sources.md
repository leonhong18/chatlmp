# SPP governing documents and sources

Everything in `src/chatlmp_spp/params/*.csv` cites one of the documents below. All are public and reachable without a login, key or registration, except the WECC path rating map, a secondary source of which no copy is kept. Versions and dates are as read on 2026-11-07 unless a row says otherwise.

## Governing documents

| Document | Version read | Effective / date | URL |
|---|---|---|---|
| **Integrated Marketplace Protocols** (cited as IMP) | Revision 121, "latest revision 11/3/2026", implements RR772. Revision 121a (pending RRs) is a separate file. | 2026-11-03 | https://www.spp.org/spp-documents-filings/?id=18162 (document 78244 "Integrated Marketplace Protocols 121 - Active Version" is the zip; 121a is document 78245) |
| **OATT Sixth Revised Volume No. 1, Attachment AE, Integrated Marketplace** (cited as AE) | All 308 sections read from SPP's public eTariff viewer. The attachment record is effective 2026-10-06 (ER26-3426-000). | Section stamps vary: 95 sections took effect 2026-04-01, most under ER24-2184-003 (RTO West); the newest read is AE 8.6.1, effective 2026-11-01 (ER26-3425-000). About 120 sections carry no stamp in the copy read. | https://sppviewer.etariff.biz (sections are static pages, `/ViewerDocLibrary/MasterTariffs/5TariffSections/<id>.htm`; the ids used are in the `url` column) |
| OATT Attachment AF (market monitoring and mitigation) | Not read. IMP 8.2 restates the mitigation rules used here. | | https://sppviewer.etariff.biz |
| SPP-MISO Joint Operating Agreement (M2M) | The copy dated 2024-11-14, Attachment 2 Section 4, read for `interchange.m2m.da_settlement` only (the Day-Ahead exchange protocol is deferred). Otherwise cited through AE Addendum 1 and IMP 4.1.8.1. | | https://www.spp.org/Documents/72719/20241114_SPP-MISO%20JOA.pdf |

Key sections used: IMP 3.1.1 (dispatch and pricing solutions, composite offers), 4.1.3 (reserve and ILC requirements), 4.1.4 (VRLs), 4.1.5 (scarcity pricing), 4.1.6 (ramp sharing), 4.2.7 (West DC Tie parameters), 4.3 and 4.4 (DA, RUC, RTBM), 4.5.3 (LMP and MCP formulas), 4.5.4 (aggregates), 8.2 (mitigation, caps); AE 1.1 F, 3.1.3, 3.1.7, 3.3.1, 3.4, 4.1.1, 6.2.5, 8.3.1, 8.3.4, 8.6.1, 9, Addendum 1, Addenda 3A-3C.

## Supporting public documents

| Document | Used for | URL |
|---|---|---|
| SPP Market Monitoring Unit, 2025 Annual State of the Market (published 2026-05-27) | Breach rates, FCA list, DC tie and expansion facts, WEIS retirement | https://www.spp.org/Documents/76798/2025_Annual_State_of_the_Market_Report.pdf |
| MMU State of the Market 2022, 2023, 2024 | First-evidenced dates for caps, floor, scarcity maxima, ramp product (2022-03-01), fast-start pricing (2022-05-18) | https://www.spp.org/Documents/69330/2022%20Annual%20State%20of%20the%20Market%20Report.pdf , https://www.spp.org/Documents/71645/2023%20Annual%20State%20of%20the%20Market%20report%20v2.pdf , https://www.spp.org/Documents/73953/2024_Annual_State_of_the_Market_Report.pdf |
| MMU Quarterly State of the Market, Spring 2026 (published 2026-07-23) | 310 MW East-West transfer, the West hub | https://www.spp.org/documents/77285/spp%20mmu%20qsom%20spring%202026.pdf |
| SPP 2021 Annual Integrated Marketplace VRL Analysis | The graduated VRL schedule ('the existing VRL curve ... effective since 3/6/2017') and the $200 spinning VRL in force in 2021 | https://www.spp.org/documents/65088/2020-2021%20vrl%20analysis.pdf |
| SPP 2025 Annual Violation Relaxation Limit Analysis | Flat $1,500 curve "implemented on June 1st, 2023"; $250 spinning VRL "since 6/2/2023" | https://www.spp.org/documents/74472/2025%20annual%20vrl%20analysis.pdf |
| SPP RTO West (SWPW) transition plan, market participant version | BA transition 2026-04-01 00:00 CPT; WACM, WAUW and Platte River load become SWPW | https://spp.org/documents/75997/2026%20rtoe%20swpw%20transition%20plan%20%E2%80%93%20market%20participant.pdf |
| SPP Markets+ program page | Planned October 2027 go-live (a separate market) | https://www.spp.org/marketsplus |
| SPP Fast Facts | Footprint yardsticks (miles, substations), East and West, as read by web fetch on 2026-11-08. Rendered client-side; figures not re-verified here | https://www.spp.org/about-us/fast-facts/ |
| WECC path rating map (a secondary source, not a governing document; no copy or URL kept) | The per-tie nominal ratings of the West DC Ties (`dc_tie.*.nominal_mw`). Only their 310 MW sum is confirmed, by the Spring 2026 QSOM; the rows are `medium` or `low` | – |

## Data terms documents

| Document | Version | URL |
|---|---|---|
| SPP Terms of Use (portal and www.spp.org) | read 2026-11-07 | https://www.spp.org/terms-conditions/ |
| SPP External Systems Acceptable Use Policy | v5.0, latest revision 2014-06-27 | https://www.spp.org/Documents/22819/SPP_External_Systems_Acceptable_Use_Policy%20Final%20Approved.pdf |

Summary: non-commercial copying and distribution with citation is allowed; commercial use needs SPP's written authorization. No public SPP product needs a login or key. This package fetches nothing: you download SPP's files yourself, under these terms, and the package reads them on your machine.

## Public data (portal)

Marketplace portal, `https://portal.spp.org`. Pages are `https://portal.spp.org/pages/<slug>` (`chatlmp_spp.files.page`). The tables cite one page, `ramp-sharing`, for the settings its text states. No row is read off a portal file: the file formats the readers rely on are constants in the code (`files.py`, `data/_read.py`), and you download the files yourself.

## Notes on the tables

1. **VRL history.** SPP's own analyses show the operating-constraint VRL was graduated ($750, $750, $1,000, $1,250, $1,500 across the loading bands) until it became a flat $1,500 on 2023-06-01, and the Regulation-Up plus Spinning VRL moved from $200 to $250 on 2023-06-02. The tables carry both periods. A replay of RT shadow prices before mid-2023 must use the graduated schedule.
2. **Reserve Zone study cadence.** AE 3.1.3 sets a semi-annual Reserve Zone configuration (effective each Jun 1 and Dec 1). IMP 4.1.3.1 adds a daily study for each zone's minimum and maximum. Both are in the tables.
3. **Ramp sharing.** The Protocol defaults (IMP 4.1.6) are not what the portal's Ramp Sharing page states: on 2026-11-07 it gave 50% (Reg-Up), 50% (Reg-Down), 100% (Spinning) and 100% (Supplemental).
4. **Single or per-BAA MEC.** AE 8.3.1 (revision effective 2017-05-11) still writes one MEC. The Protocols carry one per BAA from 2026-04-01.
5. **What the tables do not hold.** No node, pnode or settlement-location list, hub or Reserve Zone id or membership, registry count, flowgate list, operational outage posting, price or price statistic, or other value read from SPP's data files. Hubs and Reserve Zones come from the user's own registry files; a tie's status is what the user's DC-tie files say. What the readers must know about the published file formats and the portal's listings (column names, decimals, BAA codes, file names, which folders a listing holds and when it ends) is not a parameter: it is held as constants in the readers (`files.py`, `data/_read.py`, the adapters), and each file you supply is checked against them when read.
6. **What the package does quote.** The tables carry cited facts, and a few short quotes, from SPP's tariff, Protocols, market monitor reports, VRL analyses and public web pages, each with its citation. SPP's terms allow copying "with appropriate citation" and require authorization for commercial publication. Chat LMP reads carrying these citations in an Apache-2.0 repository as that copying with citation, not as a commercial publication of SPP's material; that is Chat LMP's reading of SPP's terms, not legal advice.

`area.interconnections`, `reserve.offline_eligible`, `reserve.mileage_products` and `agg.load_distribution.*` restate IMP Rev 121.

## Inputs to the node match

`chatlmp_spp.nodes.run` reads files named in its inputs file. None is in this repository: you download them yourself, and the run fetches nothing.

- Modeling reports: `SL_to_Pnode_to_Zone_with_Area.csv`, `Hub_Definitions.csv`, `Interface_Definitions.csv`, `SL_Station_BusNumber_Turbine_and_FuelType.xlsx` (its PSS/E bus number column is not read).
- EIA-860: the Generator sheet's RTO node designation, with plant coordinates.
- Flowgate and binding-constraint files: permanent and temporary flowgates, DA and RTBM binding constraints. Their IDC bus numbers are not read.
- A network slice and core built from OpenStreetMap (© OpenStreetMap contributors, ODbL 1.0).

Masked offer files are never an input: a masked code is never attributed to a unit, company or location.

## Not verified here (kept at medium or low confidence)

- Nominal West DC tie ratings (Miles City 200, Stegall 110, Sidney 200 MW, from the WECC path rating map above): only the 200 + 110 = 310 MW sum is confirmed by the market monitor.
- Onset dates of caps and floors before 2022, Order 831 compliance, and the Protocol form of MEC per BAA.
- The FERC orders for ramp (ER20-1617), fast-start pricing (EL18-35, ER20-644) and Uncertainty Reserve (ER22-914) are cited through SPP and monitor documents, not read from the orders.
