# Synthetic NYISO fixtures

Every file here is written by `tests/fixtures/make_fixtures.py` with invented values, interval stamps, days and PTIDs
and invented generator, bidder, equipment and constraint names. No value comes from a NYISO file.
`tests/test_data.py::test_fixtures_regenerate` checks that the files are exactly what the script writes.

The file layouts (names, header lines, quoting, time formats, the fall-back day's repeated hour and the
spring-forward day's skipped hour) follow NYISO's posted files. They are kept as format facts, needed only so the
readers can read the files a user downloads from NYISO.

PTIDs are invented seven-digit ids, a range NYISO's own lists do not use; only the zone names and the reference row's
name are NYISO's identifiers. The `.zip` fixtures are not committed: `tests/conftest.py` builds them from invented
text at test time (`write_zips`).

Regenerate with `uv run python tests/fixtures/make_fixtures.py`. `variants/` holds the same day under another
labelling NYISO may use (the spring-forward day's first EDT interval end written as 02:00).
