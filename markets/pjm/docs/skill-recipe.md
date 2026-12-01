# Skill recipe: driving PJM on Chat LMP

The Chat LMP core's `skills/chatlmp/SKILL.md` holds no market's rules, so PJM's recipe is here. Copy it into an agent
skill of your own if you want one.

**When to use it:** the question is about PJM's prices, constraints, reserves, or data terms, or it compares PJM with
another market.

**Steps.**
1. Check the data: `chatlmp doctor` lists PJM's files folder (input `pjm_archive`). A refused data op says what is missing
   and how to fill it; never fetch anything yourself from a script. The person downloads the files from PJM's public
   pages under PJM's terms and files them with `chatlmp pjm import --files <folder>` (`docs/guide/pjm.md`, "Where the
   files live, and how to fill them").
2. Prices: `chatlmp markets decompose --market pjm --day <day>`. Components are system energy + congestion + loss, every
   sign +1. The energy component is the load-weighted reference price, not a hub.
3. Constraints: `chatlmp markets constraints --market pjm --day <day>`; a flagged row was set by a penalty (by default
   $30,000 dispatch, $2,000 pricing), not redispatch cost. Day-ahead prices come from the pricing run.
4. Reserves: `chatlmp pjm reserves --day <day>`; read `shortage_intervals` for shortage, not the price counts.
5. Network: the public reconstructions `pjm-osm` and `pjm-ac-osm` (approximate, not PJM's model; from the data release
   2026.12.01: `chatlmp markets fetch pjm` installs both) and `chatlmp pjm contingency-graph
   --station <station>`; PJM's real model is CEII and must never be requested.
6. Back-cast: `chatlmp markets backcast --market pjm --rung E0 --days 7` (E1, E2 likewise). E1, E2 and the node matcher
   run only on the person's own files on their machine; PJM's Data Miner terms bar attempts to "derive or gain access to
   the source of the Data or methods used to compile the Data", and whether a use falls under that is the person's to
   judge under PJM's terms.

**Never:** compare PJM to an ERCOT lambda without stripping the loss component; attribute a masked offer to a unit or a
location; present an inferred value (`provenance.inferred`, on every result) as PJM's own number; republish Data Miner
data or anything derived from it.

The op help and the guide (`docs/guide/pjm.md`) carry the full statement list.
