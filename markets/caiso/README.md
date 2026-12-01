# chatlmp-caiso

The California ISO (CAISO) market package of Chat LMP: CAISO's day-ahead and
real-time market rules, with the WEIM and EDAM, as dated parameters cited to CAISO's tariff and business practice
manuals; readers for OASIS files you download yourself; and the `caiso.*` agent commands and Markets-view sections.

- **No CAISO data ships with it**, and nothing in it downloads from OASIS or any CAISO API: you download the files by
  hand and add them with `chatlmp caiso import --files <file or folder>`. Credit the California ISO wherever you show
  their content ("Source: California ISO (OASIS)").
- **The network cases** `caiso-osm` and `caiso-ac-osm` are not in this package: they come from a separate data release,
  2026.12.01 (`chatlmp markets fetch caiso` downloads it), or from a build on your machine. They are approximate public reconstructions from
  OpenStreetMap with a placeholder load, not CAISO's model, and are neither matched nor verified. Matched would mean the
  case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load
  and interchange), not that its topology, impedances, ratings, flows or prices match CAISO's; verified adds a solved AC
  case, a DC-OPF with no limit relaxed and published prices matched over at least 24 hours, which only runs on your
  machine, so it is a local-only label. `caiso-ac-osm` has physical branches only, and AC power
  flow does not converge on it yet.

The user's page is `docs/markets/caiso.md` in the Chat LMP repository; the agent guide is `docs/guide/caiso.md` here.
Licensed under Apache-2.0 (`LICENSE`, `NOTICE`).
