"""What an agent driving NYISO must be told on top of what every market shares.

The statements every market shares are the shared package's: every `markets.*` op's `--help` and
`chatlmp markets guide --market nyiso` carry them, so they are not repeated here. The one place NYISO's own sentences
live in code is this module: each `nyiso.*` op prints them in its `--help` and returns them as `conventions`, after a
pointer to the shared ones; `docs/guide/nyiso.md` states the same facts for people. `OP_FACTS` and `OP_NEXT` choose what
each generic `markets.*` op says for this market (`MarketData.notes` and `next_steps`), the most needed statement
first, because help shows up to 400 characters of them. `tests/test_agent_docs.py` holds NYISO's facts to the guide and
to each op's help, the shared ones to `markets.*` help, and that neither is copied.

Light: the standard library only.
"""
from __future__ import annotations

TERMS = ("Terms: NYISO's Legal Notice gives no licence in the site's form or content and says nothing about the data "
         "files, so redistribution is unsettled: you download NYISO's public files yourself, under its terms, they stay "
         "on your machine, and no NYISO file is committed, bundled or republished.")
NETWORK_GAP = ("Network gap: measured at one hour, the network is not matched (N1, N2, S1, S2 and S3 fail). Most 138 kV "
               "circuits in New York City and Long Island are underground cables OpenStreetMap maps poorly, so 138 kV "
               "falls well short of the Gold Book 2026 (Table VI-2). Phase shifters are not modelled; AC does not "
               "converge yet. The network is neither matched nor verified.")


FACTS: dict[str, str] = {
    "components": "Components: LBMP = reference-bus energy price + marginal loss component + congestion component. "
                  "Losses are priced in both day-ahead and real-time LBMPs (unlike ERCOT): never compare a NYISO price "
                  "to an ERCOT lambda without stripping the loss component.",
    "signs": "Signs: the posted congestion is -γC (the 'Marginal Cost Congestion' column is the negative of the "
             "tariff congestion component), so posted LBMP = reference + posted loss - posted congestion; the posted "
             "'Constraint Cost' is -μ (the negative of the shadow price). The markets.* ops report canonical signs "
             "(congestion = γC, μ >= 0); nyiso.proxy reports both (`posted_congestion`, `congestion`).",
    "reference": "Reference: Marcy is the reference bus (NYPA Marcy 345 kV, MST 2.18; posted row "
                 "NYISO_LBMP_REFERENCE). Losses and congestion are measured against it.",
    "zones": "Zones: zone prices are load-weighted averages of load buses and the zone weights are unpublished, so a "
             "zone recomputation is a fit, always marked inferred. The four external zones (PJM, NPX, O H, H Q; as "
             "--area names them: PJM, ISONE, IESO, HQ) each copy one proxy bus, and external transactions settle at "
             "proxy-bus prices, which are NYCA prices.",
    "time": "Time base: Eastern prevailing time (EPT) in the posted files, hour-beginning for day-ahead and "
            "interval-end for real time, with the 1 AM hour repeated at the fall DST change; the masked bid files are "
            "UTC.",
    "rt_intervals": "RT intervals can be irregular: RTD-CAM runs write short intervals, so weight real-time prices by "
                    "seconds, never by row count.",
    "rtc": "RTC prices are advisory except at proxy buses. RTC commits quick-start units and schedules external "
           "transactions every 15 minutes; RTD sets real-time prices, and RTC's External Interface Congestion is "
           "added at a proxy bus when a proxy-bus constraint binds.",
    "hour": "A named hour: markets.constraints is per day (mean_mu, max_mu), not per hour. Read one hour's congestion at "
            "each bus from `markets decompose --day <day> --interval <end UTC>` and the SFs from `markets sf`, then solve "
            "congestion = -Σ SF·μ; one binding constraint gives μ = -congestion/SF. Say the μ is derived, not posted. "
            "Hour beginning 09:00 EDT ends 14:00 UTC.",
    "offers": "Offer disclosure: bids are public only about four months later (first business day of month M+4 for "
              "month M), masked: no PTID, zone, per-unit schedule or mitigation flag; generator, sink and bidder IDs "
              "stay codes.",
    "who_set": "Who set a price: no op names a marginal unit, its owner or its offer. The masked bids cannot be tied to "
               "a unit, location or owner and the price files name none, so answer with the price, its components and "
               "the binding constraints, and say the unit is not knowable from public data.",
    "network": "Network: NYISO's CEII includes Gold Book Table VI-1, the TCC model and power-flow cases: never fetch or "
               "ask for them. NYC and Long Island network data are the weakest (underground cable is poorly mapped).",
    "network_gap": NETWORK_GAP,
    "inferred": "Inferred inputs: zone weights, the day-ahead commitment for E2, the CTS-enabled proxy buses and "
                "anything fitted are inferred. Provenance shows it: parameters carry `confidence` and `open:` notes "
                "(markets.params), fits carry provenance=\"inferred\", and these ops name what they assumed in "
                "`inferred` and `provenance.inferred`.",
    "urr": "Uncertainty reserves: the uncertainty-reserve curves start 9/16/2026 on the tariff page (2026-09-16; "
           "NYISO's notice says 2026-09-02, an open item), so version every back-cast by date.",
    "hosts": "Files: this package fetches nothing. NYISO posts its public files on mis.nyiso.com/public and "
             "oasis-postings.prod.nysdi.com (no login, key or registration): download them yourself, then "
             "`chatlmp nyiso import --files <folder>` files them where every op reads them.",
}


def conventions() -> dict[str, str]:
    """The facts as an op returns them (`conventions`), with the terms."""
    return {**FACTS, "terms": TERMS}


# One generic op's statements for this market, by key of `conventions()` or `SOURCES`.
SOURCES = ("Price sources: damlbmp_gen (the day-ahead generator buses, the default), damlbmp_zone, realtime_gen and "
           "realtime_zone, named with --source; a zonal source takes the reference price from the generator file of its "
           "own process.")
OP_FACTS: dict[str, tuple[str, ...]] = {
    "markets.list": ("sources", "reference", "zones"),
    "markets.decompose": ("signs", "sources", "components", "reference", "rt_intervals", "zones", "who_set"),
    "markets.constraints": ("hour", "signs", "sources", "rtc", "who_set"),
    "markets.losses": ("components", "reference", "sources"),
    "markets.sf": ("signs", "hour", "sources", "network", "network_gap"),
    "markets.nodes": ("network_gap", "network"),
    "markets.backcast": ("sources", "urr", "zones", "offers", "inferred"),
    "markets.params": ("urr", "inferred"),
}
# Lines an agent can run next: these reach what the generic ops do not (posted signs at the proxy buses, the zones and the
# read-off bar).
OP_NEXT: dict[str, tuple[str, ...]] = {
    "markets.list": ("chatlmp nyiso proxy --help  # NYISO's own facts in one place: signs, zones, time base, offers, CEII",),
    "markets.decompose": ("chatlmp nyiso proxy --start <day>  # the proxy buses by component, with the posted signs too",),
    "markets.constraints": ("chatlmp markets decompose --market nyiso --day <day> --interval <end UTC>  # one hour: every bus's "
                            "congestion; with `markets sf`, solve congestion = -Σ SF·μ for that hour's μ",
                            "chatlmp nyiso proxy --process rt --start <day>  # flow against limit on the scheduled interfaces",),
    "markets.backcast": ("python -m chatlmp_nyiso.backcast.run E0 --root <archive>  # all four sources at once, the zones with "
                         "fitted weights, E1's read-off bar",),
}


def op_notes(op: str) -> tuple[str, ...]:
    """What one generic op says for this market (`MarketData.notes`)."""
    said = {**conventions(), "sources": SOURCES}
    return tuple(said[k] for k in OP_FACTS.get(op, ()))


SHARED_POINTER = ("What every market shares (canonical signs, UTC interval ends, masked offers never attributed to a "
                  "unit, the reconstructed network and CEII, `provenance.inferred` and `provenance.basis`): "
                  "`chatlmp markets decompose --help`, and this market's brief in `chatlmp markets guide --market nyiso`.")


def block() -> str:
    """The facts as `--help` prints them, after a blank line."""
    lines = ["", "What an agent must know about NYISO, on top of what every market shares:"]
    lines += [f"- {text}" for text in conventions().values()]
    lines += ["", SHARED_POINTER]
    lines += ["", "Inline examples are below; the full guide is docs/guide/nyiso.md in the package, and `chatlmp nyiso cts` (the status alone) needs no filed files."]
    return "\n".join(lines)
