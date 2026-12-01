"""The MISO agent ops: only what the generic `markets.*` ops do not cover (docs/guide/miso.md).

| Op | Reads | Answers |
|---|---|---|
| `miso.rdt` | the power-balance files (`da_pbc`, `rt_pbc`), `rt_irsf`, ex-ante MEC, regional load | RDT shadow prices by direction, flagged where a penalty set them, and what the dual does to each side's price |
| `miso.elmp-effect` | the DA ex-ante and ex-post LMP files | ex-post minus ex-ante, per interval and per node, and which hours the ladder flags |

Every op registers through `ReadFirstOp` (chatlmp_markets.commands.common, an `Op` whose result leads with what must be read first; `MarketOp` would add this package's statements a second time): examples and `next`, an output model, a refusal with its reason
(`unavailable` for a missing archive or file, `not_found` for a day outside the archive), `partial` on cancellation
(both are jobs), `side_effects=False` (neither writes beyond its result) and `hash_extra` naming every file vintage
read. `notes` holds what every help text and the guide must tell an agent. `miso.import` (`files.py`) is the one
that writes: it files the person's own files into the archive (`side_effects=True`, not a job, not served to the UI).
"""
