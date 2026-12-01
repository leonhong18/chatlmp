# Skill recipe: MISO on Chat LMP

A section to add to an agent skill for Chat LMP (the core's `skills/chatlmp/SKILL.md` is the public one) when
chatlmp-miso is installed.

## When to use

The user asks about MISO day-ahead or real-time prices, LMP components (MEC/MLC/MCC), the RDT, ELMP (ex-post vs
ex-ante), or a MISO back-cast.

## Start here

```
chatlmp miso import --files ~/Downloads/miso   # file the reports the user saved by hand
chatlmp markets list --market miso      # structure, and which data the archive has
```

MISO's terms forbid automated access, so nothing downloads MISO's files: the user saves them by hand from MISO's public
site and `chatlmp miso import --files <folder>` files them. Read `chatlmp miso rdt --help` first: it states what every
MISO answer depends on (EST, MEC is not lambda, ex-post settles, cumulative reserves, the RDT inside every MCC, the
2025-09-30 shortage change, masked offers, the terms).

## Recipes

1. **Decompose a day.** `chatlmp markets decompose --market miso --day 2026-03-02 --limit 20` shows E0 and every
   location's MEC, MLC and MCC.
2. **The RDT.** `chatlmp miso rdt --day 2026-03-02`: direction, mu, penalty-priced, each side's price. Long windows:
   `chatlmp miso rdt --day 2026-03-02 --days 30 --detach`, then `chatlmp jobs results <job>`.
3. **ELMP.** `chatlmp miso elmp-effect --day 2026-03-02` shows ex-post minus ex-ante; ex-post settles. Do not score an
   ex-ante back-cast against ex-post prices.
4. **Back-cast.** `chatlmp markets backcast --market miso --rung E0 --days 7` (E1, E2 likewise). E2 compares against the
   ex-ante MEC in the user's own files only, is report-only, and stays on the user's machine: never publish it.
5. **Nothing filed?** The ops refuse with `unavailable` and say so; the user saves the reports by hand and files them
   (`chatlmp miso import --files <folder>`). Never fetch them by script.
6. **A report the import skips for want of a mapping.** Only the reports whose layout a MISO Readers' Guide documents
   are read out of the box; the others (five-minute prices, STR and ramp MCPs, fuel mix, look-ahead, margin, NSI and
   NAI, year-to-date constraints) need a column mapping the user writes for their own files (`<archive>/mapping.toml`;
   `chatlmp_miso/data/mapping.example.toml` is an example with invented column names).

## Never

Never request CEII; never infer a unit behind a masked offer; never script a request to a MISO host; never paste raw
MISO files or rows into anything shared, and never publish a comparison of MISO's prices.
