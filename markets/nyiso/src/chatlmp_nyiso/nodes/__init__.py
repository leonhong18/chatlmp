"""NYISO's dated node registry and its match to the rebuilt network.

| Module | What it holds |
|---|---|
| `names` | a point's published name read apart: its class (`physical`, `node`, `reference`, `external`, `virtual`, `aggregate`) and the station it goes by |
| `lexicon` | NYISO's naming lexicon: normalisation, and the `skeleton` rule for 8-character codes |
| `sources` | one loader per public record: the lists through this package's adapters, the Gold Book, the Census gazetteer, EIA-860, the OpenStreetMap plant layer. `refuse_masked` keeps masked bid files out |
| `network` | the candidate yards: NYISO's slice of the rebuilt network, as the shared matcher's sites |
| `match` | the matcher's configuration, the targets (stations), the anchors, the reference sets and the gated pass |
| `output` | the match table, the curation queue, the coverage tables and the registry rows |

The shared matcher, lexicon, graph and curation store are `chatlmp_markets.nodes`. Run it from saved files with
`python -m chatlmp_nyiso.nodes --inputs inputs.json --out <folder>` (`__main__.py`); nothing is fetched, and no market or
OpenStreetMap-derived file is shipped or written into the repository.

**What never feeds it.** Masked offer codes and any non-public model. `sources.refuse_masked` rejects a
masked bid file by name, and `match.CONFIG.masked_patterns` makes the shared matcher refuse an id that looks like one. CRPP
Appendix 5.1 is read for station names only, never for its bus numbers.

The auto-accept rule is the shared one (p at least 0.97, a high grade, two independent classes of evidence, and a
blind holdout of at least 99% on at least 50 accepts). `match.run` explains how each population is measured; where the
gate is not open, nothing is placed and every station stays in the curation queue with its evidence.
"""
