# IEEE 118-bus test case

The clearing gates (`tests/fixtures/ieee118.py`) read MATPOWER's IEEE 118-bus test case from `case118.m` in this
folder. It is not in git: MATPOWER's licence covers its code, not its case files, so the case is fetched on demand
and never redistributed (the core's docs/data.md). Fetch the public cases with `chatlmp cases fetch` and copy
`cases/ieee118/case118.m` from that data folder here; the file is git-ignored. Without it, the tests that need it skip
and say so. It is a synthetic test system, not market data.
