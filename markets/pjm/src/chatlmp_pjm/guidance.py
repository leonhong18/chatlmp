"""What an agent driving PJM must be told that the shared method does not say: PJM's values of the statements every
market makes, and PJM's own. Every `markets.*` op's help and `chatlmp markets guide` carry the shared statements for every
market (chatlmp-markets' `commands.common.NOTE`), and `chatlmp markets guide --market pjm` prints PJM's components, reference,
time base and offer lag from the records; so these are the statements on top of those, and nothing here repeats one of
them. One source for the op help (`commands/pjm.py`), the guide (`docs/guide/pjm.md`) and `AGENTS.md`;
`tests/test_agent_docs.py` holds that each statement is in the guide and in the help of each op, that the numbers
quoted are the tables', and that the shared statements stay in the shared help. `OP_NOTES` and `OP_NEXT` say which of them
each generic op carries for PJM; `PjmData.notes` and `next_steps` hand those to the `markets.*` ops, which never get edited here.

Light module: no engine imports.
"""
from __future__ import annotations


# PJM's values of the "all" row: the shared help says each of these exists and where to read it, not what PJM's is.
PJM_VALUES: dict[str, str] = {
    "components": ("Components: LMP = system energy price + congestion price + marginal loss price, published "
                   "separately at every pnode; every published component has sign +1."),
    "reference": ("Reference: the system energy price is the price at a load-weighted reference (state-estimated load "
                  "in real time, day-ahead firm load day ahead), a moving distribution of load, not a bus and not a hub."),
    "time_base": ("Time base: published in EPT, with UTC columns where the file has them; the canonical time is the "
                  "UTC interval end, and the operating day is the EPT day the interval begins in. Real time settles "
                  "every five minutes, day ahead hourly. `--interval <n>` counts from 0 at the start of the operating day, "
                  "so on an ordinary day the day-ahead interval n is the hour beginning n:00 EPT; on the 23- and 25-hour "
                  "days read the result's `intervals` list."),
    "offer_lag": "Offers are masked and published four months late (the offer-disclosure lag).",
    "no_network": ("PJM's network cases pjm-osm (DC slice) and pjm-ac-osm (physical branches only; AC does not converge "
                   "yet) are approximate public reconstructions from OpenStreetMap, not PJM's model: OpenStreetMap "
                   "plants and a placeholder load. They come from the network data release 2026.12.01: `chatlmp markets "
                   "fetch pjm` downloads, checks and unpacks them."),
}

# PJM's own statements, the hubs and shortage prices included.
PJM_ROW: dict[str, str] = {
    "no_ercot_lambda": ("Never compare a PJM price to an ERCOT lambda without stripping the loss component: ERCOT's "
                        "lambda has no losses, PJM's LMP does. Strip it as the LMP minus its loss component, signs as "
                        "published, so congestion stays in; the energy component alone drops congestion too. Say which you used."),
    "not_a_hub": "The system energy price is the load-weighted reference price, not a hub.",
    "pricing_run": ("Day-ahead prices come from the pricing run, not the dispatch run; quantities come from the "
                    "dispatch run. Real-time prices come from the five-minute pricing calculator (LPC)."),
    "penalties": ("Day-ahead constraint penalties differ by run: by default $30,000 in the dispatch run and $2,000 in "
                  "the pricing run (the pricing value since fast-start pricing began on 2021-09-01; PJM posts per-constraint overrides and has cut "
                  "named constraints' dispatch value to $2,000 since 2022-11-12). A shadow price at a penalty value was "
                  "set by that penalty, not by redispatch."),
    "dataminer_terms": ("Data Miner terms: nothing here fetches from PJM or uses a key; download the files yourself "
                        "from PJM's public pages under PJM's terms (6 requests a minute for non-members; no republishing "
                        "of the data or anything derived from it), then file them with `chatlmp pjm import --files <folder>`. "
                        "Section 2 of the terms also says: \"You may not (i) reverse engineer, disassemble, decompile, "
                        "decode, adapt, or otherwise attempt to derive or gain access to the source of the Data or methods "
                        "used to compile the Data\". The back-cast (E1, E2) and the node matcher are local tools: they run "
                        "on your own files on your machine, and nothing they produce ships with Chat LMP. Whether a given "
                        "use falls under that clause is for you to judge under PJM's terms."),
    "shortage": ("A reserve shortage interval's prices include the reserve penalty factors: the energy component can "
                 "reach $3,700 before congestion and losses. A high energy component is not by itself a shortage: check "
                 "`shortage_intervals` in `chatlmp pjm reserves --day <day>`."),
    "hubs": ("PJM's trading hubs have fixed bus factors, so a hub price is never the system energy price. The hubs, their "
             "members and factors are read from the hub file you saved (locations `hub.<name>`: a hub the file names "
             "ALPHA HUB is hub.ALPHA); nothing here lists them. Zones and aggregates have weights, interface pricing "
             "points are weighted by flow analysis."),
}

STATEMENTS: dict[str, str] = {**PJM_VALUES, **PJM_ROW}

M2M_PENALTY = ("The real-time market-to-market penalty value is an open conflict in PJM's documents ($1,000 in the tariff, "
               "$2,000 in Manual 11): a penalty flag on such a row is a report, not a settled number.")

# How far the published data goes when someone asks why a price was high (a generic op's note, beside the statements).
WHY_HIGH = ("To explain a high price, read its components: a high energy component is system-wide, only `chatlmp pjm reserves` "
            "shows a reserve shortage, and `markets constraints` gives day totals, not hours. Nothing names the unit that set "
            "a price: offers are masked and never attributed.")

# What a back-cast verdict means for PJM: every PJM bar is report-only until measured, so E2 can never pass.
E2_VERDICT = ("PJM's back-cast bars are all report-only until measured on recorded days: E2's `ok` is null (not checked), "
              "never a pass, whatever its error, so read `lambda:PJM`'s scores, not `ok`; E0 and E1 fail a day on their "
              "own checks. E2 scores only the system energy price: generation and cleared reserve echo its inputs.")

# What the rungs have been run on: a reading check is not a check against real prices.
REAL_DAYS = ("No PJM rung had run on a real day when this package was written: no real price, constraint or reserve file "
             "had been read. E0 checks that a file's published price parts add up and were read right; it compares no "
             "model price with a real one. Only E2 re-clears the market.")

# What each generic op says about PJM, most important first: help shows whole statements up to a budget per market, then
# points at `chatlmp markets guide --market pjm`; the op's result and that guide carry all of them. Keys of `STATEMENTS`.
OP_NOTES: dict[str, tuple[str, ...]] = {
    "markets.list": ("not_a_hub", "components"),
    "markets.decompose": ("not_a_hub", "why_high", "pricing_run", "shortage", "components", "reference", "time_base",
                          "no_ercot_lambda", "hubs"),
    "markets.constraints": ("penalties", "m2m_penalty"),
    "markets.losses": ("no_ercot_lambda", "reference"),
    "markets.sf": ("no_network", "penalties"),
    "markets.nodes": ("no_network",),
    "markets.backcast": ("e2_verdict", "real_days", "pricing_run", "offer_lag", "shortage"),
    "markets.params": ("penalties",),
}
_NOTE_TEXT = {**STATEMENTS, "m2m_penalty": M2M_PENALTY, "why_high": WHY_HIGH, "e2_verdict": E2_VERDICT,
              "real_days": REAL_DAYS}

FIVE_MINUTE = "rt_fivemin_hrl_lmps"
OP_NEXT: dict[str, tuple[str, ...]] = {
    "markets.decompose": (f"chatlmp markets decompose --market pjm --source {FIVE_MINUTE}  # real time, five-minute "
                          "(rt_hrl_lmps is hourly)",
                          "chatlmp pjm reserves --day <day>  # the reserve clearing behind a shortage price"),
    "markets.constraints": (f"chatlmp markets constraints --market pjm --source {FIVE_MINUTE}  # the real-time binding constraints",
                            "chatlmp pjm contingency-graph --q <contingency>  # the contingency behind a row"),
    "markets.sf": (f"chatlmp markets sf --market pjm --source {FIVE_MINUTE}  # real time: the constraints feed is five-minute",),
    "markets.backcast": (f"chatlmp markets backcast --market pjm --rung E0 --source {FIVE_MINUTE}  # the rung on real time",
                         "chatlmp pjm import --files <folder>  # file the Data Miner exports you saved"),
    "markets.nodes": ("chatlmp pjm contingency-graph --limit 20  # the station graph the public contingency list implies",),
}

# The numbers the statements quote and the table rows they are read from (`tests/test_agent_docs.py`).
QUOTED = {"tcpf.da_dispatch_run": 30000, "tcpf.da_pricing_run": 2000, "shortage.max_energy_component": 3700}


def help_block() -> str:
    """The statements as a block for an op's `--help` and MCP description (agents read help from outside the repo)."""
    return ("Read this first, on top of the rules every market shares (`chatlmp markets guide --market pjm`: PJM's facts lead "
            "its JSON in `market`, then this package's guide in `guide`, then the shared method in `text`):\n"
            + "\n".join(f"- {s}" for s in STATEMENTS.values()))


def op_notes(op: str) -> tuple[str, ...]:
    """PJM's statements for one generic op (`MarketData.notes`)."""
    return tuple(_NOTE_TEXT[k] for k in OP_NOTES.get(op, ()))


def op_next(op: str) -> tuple[str, ...]:
    """PJM's additions to one generic op's `next` (`MarketData.next_steps`)."""
    return OP_NEXT.get(op, ())


__all__ = ["M2M_PENALTY", "OP_NEXT", "OP_NOTES", "PJM_ROW", "PJM_VALUES", "QUOTED", "REAL_DAYS", "STATEMENTS", "WHY_HIGH",
           "help_block", "op_next", "op_notes"]
