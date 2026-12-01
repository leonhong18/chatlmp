# CAISO recipe for the Chat LMP skill

The core's skill (`skills/chatlmp/SKILL.md` at the repository root) is the place this belongs; this package must not edit
the core, so the recipe is kept here for whoever maintains the skill. Paste it in as a recipe:

**CAISO prices, GHG and reserves.** Everything is `chatlmp caiso ...` or `chatlmp markets ... --market caiso`, and nothing
fetches OASIS: download the OASIS files you need yourself, add them with `chatlmp caiso import --files PATH` (into
`$CHATLMP_CAISO_FILES`, else `<data>/caiso/files`), and `chatlmp caiso files` lists what is there.

1. `chatlmp markets list --market caiso` says what data is present; `chatlmp caiso footprint --on 2026-11-01` says who is in the
   EDAM (CISO, PACE, PACW, PGE) and who is WEIM-only.
2. `chatlmp markets decompose --market caiso --day 2026-10-01` gives the four-part identity
   (LMP = MCE + MCC + MCL + MGHG, signs +1). MCE is per BAA; quote it with its BAA.
3. `chatlmp caiso ghg --start 2026-10-01 --days 1` and `chatlmp caiso ir --start 2026-11-01 --days 1` are jobs; `--detach`
   then `chatlmp jobs results <id>`. `chatlmp markets backcast --market caiso --rung E0 --days 7` is the scoreboard.
4. Before quoting anything: OASIS is GMT with HE25, WEIM is real time only, public bids lag 90 days and are masked and
   never attributed to a unit or location, no op names the marginal unit, its owner or its offer.
   Credit the California ISO in any output that shows OASIS content ("Source: California ISO (OASIS)", each `caiso.*` result's `credit`); no
   copying or republishing of CAISO material except as its terms allow; no benchmarking or competitive use. No network
   case ships with the package (the Full Network Model is CEII and must never be requested). Each `caiso.*` result
   repeats these in `must_know`, and `chatlmp caiso footprint --help` has them inline.
