# Per-element research records (`chatlmp_markets.research`)

One reader of per-element research records for any market: one record format (`COLUMNS`), one set of rules applied
before any matching. Every market-specific value comes from a `RecordRules` that the market package passes in.

**Computes.** `load_records(dirs, rules)` reads each dataset's `extract/elements.csv`, in the precedence order the
market gives, and returns one frame: every row, plus `dataset`, `kv_hi`/`kv_lo`, `dup_of`, `applied` (may enter the
model), `skip` (why not), `floor` and `minimum`. `filed_rank(r, rules)` orders filed ratings, `filed_mva(r)` turns a
record's rating into normal and emergency MVA per circuit, `xfmr_pair(kv, kv_class)` gives a transformer's two classes.

**Inputs.** Dataset folders (`dataset_dirs(root, names, extra)`; it reads no environment) and a `RecordRules`:
- `excluded` (record id → reason) and `restricted` (source-document tokens): required, even when empty, so a market
  states them rather than forgets them;
- `echo` (a pattern for the market's own reports) and `echo_reason`;
- `requote_kinds`, `floor_mva`, `floor_amps`, `rank` (`RankRule`s, first match wins), `default_rank`.

**Barred rows never leave the reader.** An excluded row (its id matched whatever its case or the zero padding of its
number), a row from a restricted source (a token matched in any letter case anywhere in the row as the file has it,
every column, so a shifted column or a document named only in a quote cannot hide one), and a later dataset's re-quote
of either are dropped by `read_elements` and `load_records` before any caller sees them; only their count per dataset
and reason (`excluded`, `restricted`) survives, in `attrs["barred"]`. `tests/test_research_records.py` holds the rules.

**The rules, in order**, for the rows that remain (a row reports the first it fails): malformed (shifted columns),
status other than `existing`/`unknown`/blank, echo of a market report, derived rating, stated minimum on an element not
known built, duplicate of an earlier dataset's row. Round design floors and stated minimums on existing elements are
applied and flagged.

**Refuses.** `read_elements(path, rules)` reads only `<dataset>/extract/elements.csv`, checked on the path as given and as resolved:
any other file name or folder, or a symlink named `elements.csv` that points elsewhere, is a `PermissionError`. A held
file cannot enter by any path. `RecordRules` refuses an empty restricted token (it would match everything) and an
excluded id with no reason.

**Tolerates.** A partial tail (a short final row, an unterminated quote) and missing columns, because a collector may
still be writing. A repeated record id keeps the last copy.

**Never claims.** That a row is true. `applied` says only that no rule refused it; matching to a model branch, and which
filed rating wins, are later steps. The module holds no market's data: real records stay in the market package's
own data folder, never in git, and tests use synthetic files.
