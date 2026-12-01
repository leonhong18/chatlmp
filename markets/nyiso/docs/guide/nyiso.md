# NYISO on Chat LMP: the agent guide

How an agent drives the New York market through `chatlmp`. What every market shares (canonical signs, UTC interval ends, masked
offers, the reconstructed network, provenance) is in `chatlmp markets guide --market nyiso` and each `chatlmp markets <op> --help`.
This guide is what NYISO adds; the facts under "What you must know" are also in `chatlmp nyiso proxy --help`, which an agent can
read from outside this repository. Examples run with the market's plug-in loaded
(`CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_nyiso.plugin`).

```sh
chatlmp nyiso import --files ~/Downloads/nyiso          # file the NYISO files you downloaded (nothing is fetched)
chatlmp markets list --market nyiso                     # the market, its areas and which data it has
chatlmp markets decompose --market nyiso                # the price identity on the last filed day
chatlmp nyiso proxy --process rt --area PJM --limit 5   # proxy buses, external zones and interface flow
chatlmp nyiso cts --bid 5 --external-price 38.5         # would CTS have scheduled, and how often
```

## What you must know

These are the facts every NYISO answer rests on, on top of what every market shares. Each is also returned as `conventions` by `nyiso.proxy` and `nyiso.cts`.

**Prices.**
- **Components.** LBMP = reference-bus energy price + marginal loss component + congestion component. Losses are priced
  in both day-ahead and real-time LBMPs (unlike ERCOT). Never compare a NYISO price to an ERCOT lambda without stripping
  the loss component.
- **Signs.** The posted congestion is -γC: NYISO's "Marginal Cost Congestion" column is the negative of the tariff
  congestion component, so posted LBMP = reference + posted loss - posted congestion. The posted "Constraint Cost" is
  -μ, the negative of the shadow price. The `markets.*` ops report canonical signs (congestion = γC, μ >= 0);
  `nyiso.proxy` reports both (`posted_congestion`, `congestion`).
- **Reference.** Marcy is the reference bus (NYPA Marcy 345 kV, MST 2.18; posted row `NYISO_LBMP_REFERENCE`). Losses
  and congestion are measured against it.
- **Zones.** Zone prices are load-weighted averages of load buses and the zone weights are unpublished, so a zone
  recomputation is a fit, always marked inferred. The four external zones (PJM, NPX, O H, H Q; as `--area` names them:
  PJM, ISONE, IESO, HQ) each copy one proxy bus, and external transactions settle at proxy-bus prices, which are NYCA
  prices.
- **A named hour.** `markets.constraints` is per day (`mean_mu`, `max_mu`), not per hour. Read one hour's congestion at
  each bus from `chatlmp markets decompose --market nyiso --day <day> --interval <end UTC>`, the shift factors from
  `chatlmp markets sf --market nyiso --day <day>`, and solve congestion = -Σ SF·μ; one binding constraint gives
  μ = -congestion/SF. Say the μ is derived, not posted. Hour beginning 09:00 EDT ends 14:00 UTC.
- **Who set a price.** No op names a marginal unit, its owner or its offer. The masked bids cannot be tied to a unit,
  location or owner and the price files name none, so answer with the price, its components and the binding
  constraints, and say the unit is not knowable from public data.

**Time.**
- **Time base.** Posted files use Eastern prevailing time (EPT): hour-beginning for day-ahead, interval-end for real time,
  with the 1 AM hour repeated at the fall DST change. The masked bid files are UTC.
- **RT intervals can be irregular.** RTD-CAM runs write short intervals, so weight real-time prices by seconds, never by
  row count.
- **RTC and RTD.** RTC prices are advisory except at proxy buses. RTC commits quick-start units and schedules external
  transactions every 15 minutes; RTD sets real-time prices, and RTC's External Interface Congestion is added at a proxy
  bus when a proxy-bus constraint binds.
- **Uncertainty reserves.** The uncertainty-reserve curves start 9/16/2026 on the tariff page (2026-09-16; NYISO's notice
  says 2026-09-02, an open item), so version every back-cast by date.

**Offers.**
- **Disclosure lag.** Bids are public only about four months later (first business day of month M+4 for month M), masked:
  no PTID, zone, per-unit schedule or mitigation flag; generator, sink and bidder IDs stay codes.

**Data, network and provenance.**
- **Files.** This package fetches nothing. NYISO posts its public files on mis.nyiso.com/public and
  oasis-postings.prod.nysdi.com (no login, key or registration): download them yourself, then
  `chatlmp nyiso import --files <folder>` files them where every op reads them.
- **Names.** The zone, external-zone, proxy-bus and reference-row names this package knows (`WEST`, `H Q`,
  `PJM_GEN_KEYSTONE`, `NYISO_LBMP_REFERENCE`, …) are NYISO's own, used only to read your own files; nothing else from
  NYISO's files ships with the package beyond the file names and column layouts its readers parse. The posted signs, the identity tolerances and the files' clock are this
  package's own reading, unverified, and E0 and E1 check them on your files every run.
- **Terms.** NYISO's Legal Notice gives no licence in the site's form or content and says nothing about the data files,
  so redistribution is unsettled: you download NYISO's public files yourself, under its terms, they stay on your machine,
  and no NYISO file is committed, bundled or republished.
- **Network.** NYISO's CEII includes Gold Book Table VI-1, the TCC model and power-flow cases: never fetch or ask for them.
  NYC and Long Island network data are the weakest (underground cable is poorly mapped).
- **Cases.** `nyiso-osm` (DC: NYISO in full, its neighbours as a ring, the rest as equivalents) and `nyiso-ac-osm`
  (NYISO only, physical branches only, cut at its ties; AC does not converge on it yet) come from the market network
  release, published as release 2026.12.01: `chatlmp markets fetch nyiso` downloads, checks and unpacks them, each
  with the packed verification's label in its notice, and a local build, the alternative, needs an OpenStreetMap
  power GeoPackage. They are approximate public reconstructions (OpenStreetMap lines and plants under
  the ODbL, a placeholder load sized to the whole Eastern Interconnection, EIA-861 and Census data only to assign buses
  to areas), not NYISO's model; `chatlmp doctor` says whether they are in place, and `chatlmp markets verify --market
  nyiso --case <case folder>` measures one on your machine (docs/markets/nyiso.md lists the EIA and Census files it
  needs).
- **Network gap.** The committed verification.json measures NYISO on a copy of the Eastern network at one hour and
  labels it not matched (N1, N2, S1, S2 and S3 fail; P1 is not measured; the case notice quotes it once the network
  release that packs it is published).
  Most 138 kV circuits in New York City and Long Island are underground cables OpenStreetMap maps poorly, so 138 kV there falls well short of the NYISO Gold
  Book 2026 (Table VI-2). Phase shifters are not modelled; AC does not converge yet. The network is neither matched
  nor verified: "matched" would mean consistent with the public data the case is built from, never that its
  topology, impedances, ratings, flows or prices match NYISO's.
- **Inferred inputs.** Zone weights, the day-ahead commitment for E2, the CTS-enabled proxy buses and anything fitted are
  inferred. Provenance shows it: parameters carry `confidence` and `open:` notes (`chatlmp markets params --market nyiso
  --prefix losses.`), fits carry `provenance="inferred"`, and `nyiso.proxy` and `nyiso.cts` name what they assumed in
  `inferred` and `provenance.inferred`.

## Parameter conventions

The parameter tables ship inside the package (`chatlmp_nyiso/params/*.csv`, with `KEYS.md` listing every key):
one row per key and start date, each citing its document, version, section and URL, with a `confidence` and, below
high, a note. Read them with `chatlmp markets params --market nyiso --prefix reserves.`; check them with
`python -m chatlmp_markets.params validate <the package's params folder>`. A zone, proxy-bus or reference-row name
cites the tariff table or manual figure that names it in that spelling (the eleven load zones: Manual 11, Figure 9);
where no governing document does, the row says so, has no URL, and is marked as the name NYISO's posted price files
use, kept only to recognise your own files.

## The ops

| Op | Use it for | Needs |
|---|---|---|
| `nyiso.import --files <path>` | file NYISO files you downloaded: each file's product and day, and whether it was filed, kept, versioned or skipped (with the reason) | your saved files |
| `markets.list`, `markets.params` | the market's structure, dated parameters with citations (`--prefix data_hosts` for NYISO's hosts and terms) | nothing filed |
| `markets.decompose`, `markets.losses`, `markets.constraints`, `markets.sf` | one filed day of one price source's prices and constraints (`--source`: `damlbmp_gen`, the default, `damlbmp_zone`, `realtime_gen` or `realtime_zone`) | filed files |
| `markets.backcast --market nyiso --rung E0\|E1\|E2` | the exactness ladder on filed days | filed files; E2 also the masked bids |
| `nyiso.proxy` | each proxy bus by component, the external zones, scheduled-interface flow against limit | filed files |
| `nyiso.cts` | CTS counterparties and bid rules; with `--bid` and `--external-price`, how often the rule would have passed | the status needs nothing; a test needs real-time prices |

A `markets.*` call with no `--source` reads the day-ahead generator buses. Each reads one source at a time; all four in one
report, the zones with fitted weights and E1's read-off bar go through `python -m chatlmp_nyiso.backcast.run E0` (`--root
<folder>` for another folder of filed files). `nyiso.proxy` and `nyiso.cts` are jobs: add `--detach` and follow with `chatlmp
jobs wait <job>` and `chatlmp jobs results <job>`, or let the foreground call wait.

**Filling it.** Download the files yourself from NYISO's public site (mis.nyiso.com/public, or the object store
oasis-postings.prod.nysdi.com), under NYISO's terms, then `chatlmp nyiso import --files <folder>`. Each file's product and
delivery day come from its name (`20261105damlbmp_gen.csv`, `damlbmp_gen-20261105.csv`, a month's
`20261101damlbmp_gen_csv.zip`, the bid zips `20260701biddata_genbids_csv.zip`, the lists `generator.csv`, `load.csv`,
`activetransmissionnodes.csv`, `tp.csv`), and it is copied to `<root>/<product>/<YYYY-MM-DD>/`. The root is
`$CHATLMP_NYISO_ARCHIVE` when set, else `nyiso/files` in Chat LMP's data directory, beside `nyiso/backcast` (the
back-cast store) and `nyiso/nodes` (an installed node registry). None of them is inside `markets/nyiso`, the network
release's folder, which a fetch or a local build replaces whole. Your files are only
read.
A file you import again is `kept`; new bytes under a name already filed (NYISO's correction) are `versioned`, kept beside
the first as `<stem>__<sha12>.<ext>`, and the newest download is read. A real-time daily file saved before its operating
day ended is `skipped`: it holds only part of the day. A list with no date in its name is filed under the day it is
imported (Eastern time).

```sh
chatlmp nyiso import --files ~/Downloads/nyiso
CHATLMP_NYISO_ARCHIVE=/path/to/filed chatlmp nyiso proxy --start 2026-07-14 --days 7
```

**When something is missing, the ops say so.** Nothing filed is `unavailable` (exit 4) naming the file, why it is absent
and how to get it. `--start` names calendar days: a day with no file, an unreadable file, or a price file that is not the
whole day (intervals missing, or downloaded during its day so that its later rows are RTC advisory prices) goes under
`days_without_data` and adds nothing to the result, and none filed at all is `not_found`; what the adapters noticed in
the files is in `issues`. A file NYISO corrects under the same name is read once, from its newest download; the earlier
copy is named in `issues`. Bad flags are `invalid_input`.

## CTS and the proxy buses

- **CTS** runs with PJM (since 2014-11-04) and ISO-NE (since 2015-12-15) on 15-minute schedules at the AC interface buses.
  A CTS interface bid is scheduled when the forecast sink price minus the forecast source price is at least the bid, and is
  due 75 minutes ahead. On an import NYISO's posted LBMP at the proxy bus is the sink and `--external-price` the source;
  on an export, the reverse. Bid limits come from `caps.cts_interface_bid`.
- **What is not public.** NYISO's published CTS forecast prices are unavailable (P-42 was not reachable when checked), and CTS bids appear only
  in the masked transaction bids about four months later, so a replay uses the posted RTD LBMP for the NYCA side and your own
  `--external-price` for the other side, and says so in `inferred`.
- **Non-competitive proxy buses** (MST 17.1.6.3) price at the RTD LBMP unless RTC is constrained at the bus. When it is,
  the price depends on the constraint's direction and the sign of RTC's own proxy LBMP: RTD plus RTC's External Interface
  Congestion, or, on an import-constrained interval with RTC's price at or below zero, the minimum of the RTD LBMP and
  zero. There is no import floor and no export cap. NYISO does not publish RTC's constraint state or proxy prices, so
  `nyiso.proxy --noncompetitive` refuses with that reason, and the tables do not say which buses are non-competitive.

## Back-casts

`markets.backcast --market nyiso --rung E0` scores the identity. Hard bars on filed days are E0 (the identity within $0.01
day-ahead and $0.02 real time) and E1's single-constraint shift-factor read-off, day-ahead and at buses inside New York,
within 0.01 (one rounding step of prices posted to the cent: a format-derived tolerance, not a NYISO value); the
zones, E1's held-out residuals, the real-time read-off and E2 are report-only until measured. E2 re-clears against masked offers
on an inferred commitment; it never attributes an offer to a unit. An E2 hour whose bid load, interface flow or constraint
report is missing is not cleared and is named, never scored as zero.

`ok` is true, false or null: null means not checked (no hard bar applied, as for E2, and for E1 through `markets.backcast`,
which does not score the read-off), and is never a pass. `backcast.run` exits 0 only on true, and fails a rung with nothing
to score.

Reading the constraint and interface files: real-time constraints, interface flows and PAR flows repeat some stamps around
RTD-CAM runs and carry stamps off the 5-minute grid, and a proxy bus also carries external-interface congestion the
limiting-constraint files do not list, so E0's check that congestion vanishes in unconstrained hours exempts proxy buses.
In real time the constraint list skips stamps and RTD-CAM intervals, so that check runs on the day-ahead sources only. `ACTIVE DNI` rows are inter-hour interchange limits, not transmission constraints; their
posted cost can be positive, so E1 leaves them out.
