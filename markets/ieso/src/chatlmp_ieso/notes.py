"""What an agent driving IESO must be told: the statements every market makes, and IESO's own.

Each statement is written exactly once, here. `docs/guide/ieso.md` quotes every one of them word for word and
`commands.ieso` puts them into the help of its ops, as comments on runnable examples, so an agent that has only `--help`
still reads them. The generic `markets.*` ops take theirs through `data.market_data.IesoData.notes`: an op's help shows
them whole up to the shared budget and then points at `markets guide --market ieso`; its result (`market_notes`) and
that guide carry every one. `tests/test_docs_statements.py` holds all of these to this table.

The `markets.*` ops' help carries every market's statements itself (`chatlmp_markets.commands.common.NOTE`), so
`OP_STATEMENTS` adds only what is IESO's own on top of it: `BASE_COVERED` lists the statements that add nothing to the
shared wording and so stay out of the generic help, while the guide keeps them. A statement's place in its tuple is its
priority: the budget keeps the first ones.

This module is light (no engine imports). Keep each text on one line and free of a double hyphen and of `#`.
"""
from __future__ import annotations

from .reports import ATTRIBUTION, DOWNLOAD_URL

# id -> the statement. The first eight are every market's ("all"), the rest IESO's own row.
STATEMENTS: dict[str, str] = {
    "components": "An IESO LMP is the reference price plus a loss component plus a congestion component, all added "
                  "(loss = marginal loss factor x reference); an intertie LMP also adds the external congestion and "
                  "NISL prices (ICP = external congestion + NISL).",
    "reference": "The reference is one bus for all of Ontario, Richview Transformer Station (Market Rules); the price "
                 "files mark its row with a label ending in .REFERENCE:LMP.",
    "time_base": "Hours are EST hour-ending 1 to 24 all year, with no daylight-saving gap or repeat.",
    "offer_lag": "Offer-disclosure lag: none to wait for, because IESO never publishes offers or bids at any lag.",
    "masked": "No masked offer is ever attributed to a unit or a location; IESO publishes none to attribute.",
    "terms": f"IESO's public reports ({DOWNLOAD_URL}) need no key and no login: download them yourself and copy them "
             "in with chatlmp ieso import --files PATH; this package never downloads, and every reproduction carries IESO's "
             "copyright notice.",
    "network": "The network is reconstructed from OpenStreetMap plus published limits and inferred factors; the real "
               "model is CEII and must never be requested.",
    "inferred": "Inferred inputs (fitted shift factors, fitted zonal weights, a fundamental reference price) are never "
                "presented as published: provenance.inferred lists them on every markets op, and provenance.inputs of "
                "an ieso op lists its published and caller-assumed inputs and has nothing inferred.",
    "currency": "Every IESO price and money figure is in Canadian dollars (CAD, written C$) and nothing is converted: "
                "never read one as US dollars or compare it with a US market's figure without converting it.",
    "dam_demand": "Day-ahead demand is the IESO forecast (average in Pass 1 and Pass 3, peak in Pass 2), not bid-in "
                  "load.",
    "replay": "Offers are never public, so replaying the day-ahead market is impossible and refused with that reason: "
              "rung E2 is a fundamental reference-price model and never a re-clear, and E3 and E4 stay impossible.",
    "fundamental": "Rung E2 models the reference price from heat rate x public fuel prices, realised nuclear, hydro and "
                   "wind output and imports modelled from neighbours' prices, against day-ahead Total Energy less virtual "
                   "supply (exports are inside it); every model input is labelled inferred, the price is inferred "
                   "whatever went in, and its C$5 to C$15 median target is report-only until measured.",
    "e2_basis": "E2's output and gas capacity are realised real-time values (GenOutputCapability, created during the "
                "delivery day) scored against the day-ahead reference price set the day before, so part of its error is "
                "the day's own deviation; an hour with a blank or missing value is not modelled and is named in reasons.",
    "location_cut": "A price file holding only the reference row is refused, but one cut at a later location boundary "
                    "reads as complete: IESO publishes no location list, so compare a day's location count with another "
                    "day's file or the node registry before trusting a pass.",
    "e0_energy": "E0's one-reference-price check holds by construction for IESO, because the reference price is copied "
                 "from the reference row; the identity against that row is what tests that LMP minus loss minus "
                 "congestion is one value per hour.",
    "shadow_lag": "Constraint shadow prices are published at least 5 days after the trading day; until then a "
                  "constraints or E1 request for that day is refused or reports the day without data.",
    "retention": "The IESO site keeps each report online only for a limited time (IESO's Data Directory lists the "
                 "periods); anything older is gone, so download what you need while it is there.",
    "loss_size": "Loss components are a large share of an IESO price: never compare an IESO price with a lossless "
                 "price, such as another market's system energy price, without removing the loss component.",
    "loss_sign": "markets losses reports the shared sensitivity ell = -loss / reference, so an IESO marginal loss factor "
                 "(loss / reference) is -ell.",
    "loss_fit": "A fitted loss factor is one constant per location, and an IESO loss component moves with the flow pattern, "
                "so E1's held-out loss residual is report-only and large: read it in the loss block of markets sf and "
                "as loss_heldout in the scores of markets backcast.",
    "clipping": "Prices are clipped to [-C$100, C$2,000] per MWh, and when the reference price is clipped the loss and "
                "congestion components are re-split.",
    "global_adjustment": "The Global Adjustment is outside the market and outside every LMP: all-in cost is OEMP plus "
                         "Global Adjustment plus other charges, with the Global Adjustment labelled out of market.",
    "radial": "Interties are radial zones, not network, and Ontario has no market-to-market process with its "
              "neighbours.",
    "attribution": f"Attribution is required on anything reproduced from IESO data, verbatim: {ATTRIBUTION}",
    "ieso_licence": "The parameter tables restate and quote IESO documents; that IESO content is not under the package's "
                    "Apache-2.0 licence and is not sublicensable: IESO grants a limited, non-exclusive, "
                    "non-sublicensable, non-transferrable licence to use and reproduce the Content, with its notice.",
    # What agents under test got wrong or could not find (the agent-documentation test), so these come first in the
    # results and help they actually read.
    "start_here": "Read this market's own guide, in plain text, with python -m chatlmp_ieso.guide; the text field of "
                  "markets guide is the shared method, and this market's facts are under market and market_notes.",
    "cannot_tell": "IESO's public data cannot tell you which unit or fuel set a price or what anyone offered (offers are "
                   "never public), the real network (CEII, reconstructed here), bid-in day-ahead demand (the demand is "
                   "IESO's forecast), shadow prices of the last 5 days, or prices older than the site keeps online.",
    "date_flags": "The date flags differ by op: markets decompose, constraints, losses and sf take day; markets params "
                  "takes at; markets backcast, ieso interties and ieso oemp take start and days.",
    "hour_index": "The interval flag of markets decompose takes an hour's index in the day (on a day-ahead source, "
                  "hour-ending minus 1) or its UTC interval end; the result names the UTC end, so check it is the hour "
                  "you meant.",
    "constraints_daily": "markets constraints sums each constraint over the whole day and has no per-hour view, so it "
                         "cannot show that a constraint bound in a named hour.",
    "params_keys": "Parameter keys group by prefix, among them caps. (price limits), data_terms. (what IESO publishes and "
                   "when), penalties., interchange., reserves. and settlement.; markets params filters by prefix.",
}

# Statements the shared `markets.*` help already makes in the same terms: id -> the key of `common.NOTE` that does.
BASE_COVERED: dict[str, str] = {"masked": "masked", "network": "network", "inferred": "inferred"}

# The statements each op's help must carry, on top of the shared notes for a `markets.*` op. Keep ops to what they touch.
OP_STATEMENTS: dict[str, tuple[str, ...]] = {
    "ieso.interties": ("currency", "components", "reference", "radial", "time_base", "clipping", "loss_size", "terms",
                       "attribution", "inferred", "start_here", "date_flags"),
    "ieso.oemp": ("currency", "global_adjustment", "time_base", "clipping", "terms", "attribution", "inferred",
                  "start_here", "date_flags"),
    "markets.list": ("start_here",),
    "markets.guide": ("start_here", "cannot_tell", "date_flags", "hour_index", "constraints_daily", "params_keys",
                      "attribution"),
    "markets.decompose": ("currency", "loss_size", "components", "reference", "hour_index", "date_flags", "time_base",
                          "clipping", "terms", "attribution"),
    "markets.constraints": ("currency", "constraints_daily", "shadow_lag", "date_flags", "time_base", "terms",
                            "attribution"),
    "markets.losses": ("currency", "loss_sign", "loss_size", "loss_fit", "components", "reference", "date_flags",
                       "attribution"),
    "markets.sf": ("shadow_lag", "loss_fit", "date_flags", "attribution"),
    "markets.backcast": ("currency", "replay", "fundamental", "offer_lag", "dam_demand", "shadow_lag", "loss_fit",
                         "date_flags", "e2_basis", "e0_energy", "location_cut", "attribution"),
    "markets.params": ("currency", "params_keys", "clipping", "date_flags", "attribution", "ieso_licence"),
    "ieso.import": ("terms", "retention", "attribution"),
}

# What to run next for IESO, on a generic op's `next` (`IesoData.next_steps`): runnable, from outside the repository.
NEXT_STEPS: dict[str, tuple[str, ...]] = {
    "markets.list": ("python -m chatlmp_ieso.guide",),
    "markets.guide": ("python -m chatlmp_ieso.guide",),
    "markets.decompose": ("python -m chatlmp_ieso.guide", "chatlmp markets decompose --market ieso --source rt_lmp --limit 50",
                          "chatlmp ieso interties"),
    "markets.constraints": ("python -m chatlmp_ieso.guide", "chatlmp markets constraints --market ieso --source rt_lmp",
                            "chatlmp ieso import --files ~/Downloads/ieso"),
    "markets.losses": ("chatlmp markets losses --market ieso --limit 50", "chatlmp ieso interties"),
    "markets.sf": ("chatlmp markets sf --market ieso --source rt_lmp",),
    "markets.backcast": ("chatlmp markets backcast --market ieso --rung E0 --source rt_lmp",
                         "chatlmp markets backcast --market ieso --rung E2", "python -m chatlmp_ieso.guide"),
    "markets.params": ("chatlmp markets params --market ieso --prefix caps.",
                       "chatlmp markets params --market ieso --prefix data_terms."),
}
