# Recipe: driving SPP with the Chat LMP skill

The core's skill (`skills/chatlmp/SKILL.md` in the repository) teaches the shared workflow. It has no slot for a market
package, so this recipe ships with the package. To use it, paste it after the core's skill or add it to your own skill.

**When:** the task names SPP, the Southwest Power Pool, East/West MEC, SWPP, SWPW, the West DC Ties, or a `spp.*` op.

**First.** Run these two (they need no data):

```sh
chatlmp spp areas                                          # the areas, each one's energy price, and `must_know`
chatlmp markets params --market spp --prefix data.terms.   # SPP's terms for its files, each row cited
```

**Always.**
- Quote a price with its balancing area (SWPP or SWPW). There is no single SPP price.
- Use the GMT columns; interval ends in results are UTC.
- Say whether a shadow price is VRL-priced (an administrative $1,500), market-to-market (MISO's shadow price) or a redispatch
  cost. `markets constraints --market spp` flags the VRL-priced rows and counts market-to-market rows in `m2m_rows`, apart from
  `penalty_priced_rows`.
- When a result leads with `synthetic` (`provenance.synthetic` is true), its numbers are invented test data. Say so, and never present them as real market results.
- Never attribute a masked offer to a unit, company or location. Never request or use CEII.
- Say what `provenance.inferred` lists, on `spp.*` and `markets.*` results alike.
- Cite SPP wherever you show its numbers: every `spp.*` and `markets.*` result on SPP carries the citation at its top
  level (`credit`).
- SPP's files allow non-commercial use with citation; commercial use needs SPP's written permission.

**When data is missing,** read the refusal: `unavailable` names your SPP files folder (`$CHATLMP_SPP_FILES`) or the unknown
parameter. Do not fetch anything yourself: the user downloads SPP's files and `chatlmp spp import --files PATH` copies them in. The details are in `chatlmp spp areas --help`.

**Worked example.**

```sh
chatlmp spp areas --day 2026-11-07
chatlmp markets decompose --market spp --day 2026-11-07 --limit 20
chatlmp markets constraints --market spp --day 2026-11-07
chatlmp spp dc-ties --day 2026-11-07
chatlmp markets backcast --market spp --rung E0 --days 7
```
