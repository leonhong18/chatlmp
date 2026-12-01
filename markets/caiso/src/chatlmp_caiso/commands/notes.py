"""What an agent must be told about CAISO: one sentence each, in one place. Every `caiso.*` op carries all of them in its help and in its result (`provenance.must_know`);
`docs/guide/caiso.md` states each. Every `markets.*` op's help already carries the shared statements of the "all" row
(`chatlmp_markets.commands.common.NOTE`), so `GENERIC` adds only what is CAISO's own: never "masked" or "network", which
say what the shared statements say. The generic ops read `GENERIC` and `NEXT` through `MarketData.notes` and `next_steps`
(`backcast/provider.py`): a result's `market_notes` and `markets guide --market caiso` carry every statement, and help shows
them in order up to the shared budget (400 characters) and then points at the guide, so each op's most important one goes
first. `tests/test_agent_docs.py` holds all of it.

Each fact has its own id so a test can name what is missing. Keep the sentences plain and self-contained: an agent reads
them from outside the repository, so each must stand without any pointer to a file."""
from __future__ import annotations

from .. import files as FILES

TERMS_CODE = FILES.TERMS_CODE
CREDIT = FILES.CREDIT

FACTS: dict[str, str] = {
    "components": "A CAISO LMP has four components, all with sign +1: LMP = MCE (energy) + MCC (congestion) + MCL (loss) "
                  "+ MGHG (greenhouse gas). Never compare it with a lossless price without adding the loss component "
                  "back.",
    "lambda": "A system lambda (one system-wide energy price with no loss component, as some markets publish) has no "
              "CAISO counterpart: CAISO has no such single number. The nearest thing is the MCE of a named BAA, quoted "
              "with that BAA: it sits on the BAA's distributed-load reference and leaves out congestion, loss and GHG, so "
              "it is not like-for-like with a system lambda, and a CAISO LMP also carries MCL and MGHG.",
    "reference": "Energy and loss are measured against the Market Area's distributed-load reference (a weight set on "
                 "losses.reference.energy), not a single bus. `markets losses` reports the loss factor l = -MCL/MCE against it.",
    "mec_per_baa": "The energy component is per balancing authority area (MEC per BAA), not system-wide: quote an energy "
                   "price only with its BAA.",
    "time_base": "OASIS times are GMT; day-ahead files also carry the Pacific operating date and hour, and the repeated "
                 "fall-back hour is hour-ending 25 (HE25). Results give interval ends in UTC: hour-ending N Pacific ends "
                 "N + 7 hours after 00:00 UTC of the operating date in daylight time, N + 8 hours in standard time.",
    "offer_lag": "Offers are disclosed on a lag: public bids appear 90 days after the operating day (T+90), masked, with "
                 "no location and no awards.",
    "masked": "Masked offers are never attributed to a unit or a location; do not try.",
    "not_named": "No op names the marginal or price-setting unit, a unit's owner or its offer, and none links a node or a "
                 "masked bid resource to a plant: say the data does not show it, and do not infer one from prices, names "
                 "or timing.",
    "terms": f"OASIS data is used under the {TERMS_CODE}. Credit the California ISO in any "
             f"output that shows OASIS content (\"{CREDIT}\"). CAISO's terms allow no copying, reproducing or "
             "republishing of its material except as authorized; they authorize use that keeps CAISO's notices intact "
             "and credits the California ISO. Never redistribute the files or their rows. "
             "No benchmarking, monitoring or competitive use of the API.",
    "network": "The network cases caiso-osm (DC) and caiso-ac-osm (physical branches only; AC does not converge yet) are "
               "approximate public reconstructions from OpenStreetMap, with OpenStreetMap's plants and a placeholder "
               "load (no EIA-860 generator or EIA-930 load is placed on them), and not CAISO's model. They come from the "
               "data release 2026.12.01 (`chatlmp markets fetch caiso`), or a local `chatlmp markets build caiso`, not "
               "from this package. The real CAISO Full Network Model is CEII and must never be requested.",
    "inferred": "Inferred inputs: a node's BAA (from the Market's locations, else the BAA whose published energy price "
                "the node's matches that day, else the BAA id its name starts with, else CISO); shift and loss factors (fitted from published prices, E1); E2's commitment and supply (masked "
                "offers, spread by public fleet shares). Results show it: `provenance.inferred` on caiso.* ops, `method` "
                "in `markets sf`, `variant` in `markets backcast`, and each rung's `bar` text in `markets list` says "
                "whether it gates or is report-only; `markets decompose` and `markets losses` print a node's `area` "
                "without saying it was inferred, so read this first.",
    "weim": "WEIM is real time only. EDAM balancing authority areas are CISO, PACE, PACW and, from 2026-10-01, PGE. "
            "WEIM-only nodes show $0 in day-ahead files, and `markets decompose` drops them, so its --location filter "
            "returns no row for one: such a node has no day-ahead price to quote.",
    "ghg": "The day-ahead GHG component was identically zero before the EDAM go-live on 2026-05-01 and can be nonzero "
           "after it; Washington's GHG area starts 2027-01-01.",
    "reserves": "Imbalance reserves (IRU, IRD) and reliability capacity (RCU, RCD) exist only from 2026-05-01 and are "
                "outside the AS cascade (regulation, spinning, non-spinning cascade; IR does not).",
    "pricing_run": "Prices are set by the pricing run's penalty parameters (scaled to the $1,000 soft cap, or $2,000 "
                   "under the hard-cap regime), not by the scheduling-run penalties.",
    "history": "OASIS serves a rolling window of past days, not the full history: a day older than that window can no "
               "longer be downloaded, so keep the files you download.",
    "gated": "No op here fetches anything, from OASIS or any CAISO API: download OASIS files "
             f"yourself and add them with `chatlmp caiso import --files PATH`, which copies them into ${FILES.FILES_ENV} "
             "(else <data>/caiso/files).",
}

# which of CAISO's own facts each generic op's help adds (the op it is about must not make an agent read another's help
# first), on top of the shared statements every `markets.*` op carries
GENERIC = {
    "markets.decompose": ("components", "mec_per_baa", "lambda", "reference", "weim", "time_base", "not_named", "inferred",
                          "terms", "gated"),
    "markets.constraints": ("pricing_run", "not_named", "time_base", "terms", "gated"),
    "markets.losses": ("reference", "components", "inferred", "terms", "gated"),
    "markets.sf": ("components", "inferred", "terms", "gated"),
    "markets.nodes": ("weim", "inferred", "terms", "gated"),
    "markets.backcast": ("components", "mec_per_baa", "offer_lag", "inferred", "terms", "gated"),
    "markets.params": ("reserves", "pricing_run", "weim", "ghg", "terms"),
}

# what a generic op's `next` adds for CAISO
NEXT = ("`chatlmp caiso files` says which OASIS files are in your folder; `chatlmp caiso footprint --help` lists the "
        "CAISO ops",)
NEXT_BY_OP = {
    "markets.decompose": ("`--interval` counts from 0 through the day's `intervals`, or takes a UTC end: hour-ending 17 "
                          "Pacific in October is `--interval 16`, the interval ending 00:00 UTC the next day",),
}

# every CAISO op carries every fact, in `--help` and in each result's `provenance.must_know`
OPS = {op: tuple(FACTS) for op in ("caiso.footprint", "caiso.ghg", "caiso.ir", "caiso.files", "caiso.import")}


def facts(ids) -> list[str]:
    return [FACTS[i] for i in dict.fromkeys(ids)]


def lines(ids) -> list[str]:
    """Facts as help lines (the `next:` block of `--help`), each prefixed so it reads as a statement, not a command."""
    return [f"must know: {t}" for t in facts(ids)]


__all__ = ["CREDIT", "FACTS", "GENERIC", "NEXT", "NEXT_BY_OP", "OPS", "TERMS_CODE", "facts", "lines"]
