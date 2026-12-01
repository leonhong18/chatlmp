"""Per-element research records, read generically over one record format (`COLUMNS`), for any market.

Each dataset holds `<dataset>/extract/elements.csv` (one row per element per source). Files may be partial while a
collector is still running, so a short or malformed tail is tolerated and every row is re-read on each load.

Rules applied here, before any matching (a market package passes its own values in a `RecordRules`):
- **Barred rows never leave this module.** Excluded rows (`RecordRules.excluded`, record id → reason; the id matched
  whatever its case or the zero padding of its number) and rows from restricted sources (`RecordRules.restricted`,
  source-document tokens, matched in any letter case anywhere in the row as the file has it, every column, so a shifted
  column cannot hide one) are never re-admitted through another file, nor is a later dataset's re-quote of either (a
  row of `requote_kinds` quoting the same element). `read_elements` and `load_records` drop them before any caller
  sees them, so no path can read their names, codes or quotes; only their count per dataset and reason (`excluded`,
  `restricted`) survives, in `attrs["barred"]`. (A reader that only flagged them would leave every caller that ignored
  the flag reading them.)
- **Status.** Only `existing` and `unknown` rows describe the network a model shows; planned, under-construction and
  retired rows stay in the table but are never applied.
- **Echoes of a market's own reports** (`RecordRules.echo`, a rating that is the market's published constraint limit)
  are not filings: the market-observed layer reads those limits from the market's archive, so they are skipped.
- **Derived ratings** (a collector's own conductor calculation, "DERIVED ... not a stated rating") are not filings:
  the model derives its own from the conductor, so they are skipped.
- **Stated minimums** ("at least N MVA", "minimum 3000 A", "or greater": where the basis says so, or the basis is
  unstated and the quote does) are lower bounds. On an `existing` element a stated minimum is a sourced lower bound,
  better than a typical value: it is used as filed and flagged (`minimum`). On any other row it is a design target:
  skipped.
- **Re-quoted rows.** One dataset's row that repeats another's line row (same circuit, kV and length) or transformer
  row (same row name, kV and MVA, matched one for one, since a station's equal units are separate rows) is marked
  `dup_of` the earlier one, for the source kinds in `RecordRules.requote_kinds`, so a nameplate is never counted twice.
- **Malformed rows.** A row whose `confidence` is not high, medium, low or blank has its columns shifted against
  `COLUMNS` (a free-text field with an unquoted comma), so no value in it can be trusted: it is skipped.
- **Round design floors** (`RecordRules.floor_mva`, `floor_amps`) are used as filed, flagged (`floor`), and never
  scaled by conductor.
- Only a dataset's `extract/elements.csv` is ever read, and `read_elements` refuses any other file, so a held file
  cannot enter a model by any path; it takes the market's `RecordRules`, so it never returns a barred row either.

Nothing here knows a market: every id, source name, pattern and floor comes from the `RecordRules`. The neutral
patterns (`DERIVED`, `MINIMUM`, `UNSTATED`, `TOTAL`, `BOTH`) describe the record format itself.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

EXTRACT, ELEMENTS = "extract", "elements.csv"  # the only folder and file name read_elements accepts
COLUMNS = ["record_id", "element_type", "from_station", "to_station", "from_code", "to_code", "kv", "circuits",
           "circuit_id", "length_mi", "conductor", "conductor_type", "size_kcmil", "bundle", "rating_normal_mva",
           "rating_emergency_mva", "rating_amps", "rating_basis", "r_pu", "x_pu", "b_pu", "z_base_mva", "r_ohm", "x_ohm",
           "series_comp_pct", "xfmr_mva", "xfmr_z_pct", "status", "in_service_year", "owner", "lat_from", "lon_from",
           "lat_to", "lon_to", "source_kind", "source_title", "source_url", "source_locator", "retrieved", "quote",
           "confidence", "notes"]
NUMERIC = ["circuits", "length_mi", "size_kcmil", "bundle", "rating_normal_mva", "rating_emergency_mva", "rating_amps",
           "r_pu", "x_pu", "b_pu", "z_base_mva", "r_ohm", "x_ohm", "series_comp_pct", "xfmr_mva", "xfmr_z_pct",
           "in_service_year", "lat_from", "lon_from", "lat_to", "lon_to"]
APPLIED_STATUS = {"existing", "unknown", ""}
CONFIDENCE = {"high", "medium", "low", ""}  # anything else in that column is a shifted row
DERIVED = re.compile(r"^\s*derived|not a stated rating|not stated by source", re.I)
MINIMUM = re.compile(r"\bminimum\b|\bat least\b|\bor greater\b|\bno less than\b", re.I)
UNSTATED = re.compile(r"^\s*$|^unknown|as stated", re.I)  # a basis that does not say what the value is
TOTAL = re.compile(r"\btotal\b|\bcombined\b", re.I)  # a rating basis stating the sum over the record's circuits
BOTH = re.compile(r"\bboth\b|double.circuit", re.I)
ECHO_REASON = "echo of the market's published limits (read from its archive instead)"
FRAME_COLUMNS = ["dataset", *COLUMNS, "dup_of", "kv_hi", "kv_lo", "applied", "skip", "floor", "minimum"]


@dataclass(frozen=True, kw_only=True)
class RankRule:
    """One rung of a market's filed-rating precedence: the first rule whose every given field matches a record gives
    its rank and label. `basis` is a pattern searched in the rating basis."""

    rank: int
    label: str
    kinds: tuple[str, ...] = ()
    element_types: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ()
    confidences: tuple[str, ...] = ()
    basis: str | re.Pattern | None = None

    def matches(self, r) -> bool:
        if self.kinds and r.source_kind not in self.kinds:
            return False
        if self.element_types and r.element_type not in self.element_types:
            return False
        if self.statuses and r.status not in self.statuses:
            return False
        if self.confidences and r.confidence not in self.confidences:
            return False
        return self.basis is None or _rx(self.basis).search(str(r.rating_basis or "")) is not None


@dataclass(frozen=True, kw_only=True)
class RecordRules:
    """What one market package passes in. `excluded` and `restricted` have no default: a market states them, even
    when empty. `echo` is the pattern of the market's own report names in a rating basis, source URL or title."""

    market: str
    excluded: Mapping[str, str]
    restricted: Sequence[str]
    echo: str | re.Pattern | None = None
    echo_reason: str = ECHO_REASON
    requote_kinds: tuple[str, ...] = ("ferc_form1",)
    floor_mva: tuple[float, ...] = ()
    floor_amps: tuple[float, ...] = ()
    rank: tuple[RankRule, ...] = ()
    default_rank: int = 4

    def __post_init__(self):
        for token in self.restricted:
            if not isinstance(token, str) or not token.strip():
                raise ValueError(f"{self.market}: a restricted source token must be non-empty text, got {token!r}")
        for rid, reason in self.excluded.items():
            if not str(reason).strip():
                raise ValueError(f"{self.market}: excluded record {rid!r} needs a reason")
        if self.echo is not None:
            _rx(self.echo)


def _rx(p: str | re.Pattern) -> re.Pattern:
    """A pattern as given when compiled; a plain string compiles case-insensitively."""
    return p if isinstance(p, re.Pattern) else re.compile(p, re.I)


def dataset_dirs(root: Path | None, names: Sequence[str], extra: Sequence[Path | str] = ()) -> list[Path]:
    """Research datasets that have an `extract/elements.csv`, in precedence order: `extra` first, then `names` under
    `root`. Reading no environment or settings: the market package decides where its datasets live."""
    dirs = [Path(p) for p in extra] + ([Path(root) / n for n in names] if root is not None else [])
    found = [d for d in dirs if (d / EXTRACT / ELEMENTS).is_file()]
    if not found:
        logger.warning("no research records available: no filed records for this market")
    return found


def _check_extract(path: Path) -> None:
    """Refuses anything but `<dataset>/extract/elements.csv`, the path as given and as resolved (a symlink named
    `elements.csv` is judged by what it points at)."""
    for p in (path, path.resolve()):
        if p.name != ELEMENTS or p.parent.name != EXTRACT:
            raise PermissionError(f"{path}: only a dataset's {EXTRACT}/{ELEMENTS} is read")


def _id_key(rid) -> str:
    """A record id compared without case or the zero padding of its number (`HELD-01` is `held-1`)."""
    return re.sub(r"(?<=-)0+(?=\d)", "", str(rid).strip().lower())


def _barred(raw: pd.DataFrame, rules: RecordRules) -> pd.Series:
    """Per row of a file as read (every column still text, extra columns too): 'excluded', 'restricted' or ''."""
    out = pd.Series("", index=raw.index, dtype=object)
    if not len(raw):
        return out
    excluded = {_id_key(k) for k in rules.excluded}
    out[raw.record_id.map(_id_key).isin(excluded)] = "excluded"
    hay = raw.astype(str).agg(" ".join, axis=1).str.casefold()  # every column: a shifted row is still caught
    restricted = pd.Series(False, index=raw.index)
    for k in rules.restricted:
        restricted |= hay.str.contains(k.casefold(), regex=False)
    out[(out == "") & restricted] = "restricted"
    return out


def _read(path: Path, rules: RecordRules) -> pd.DataFrame:
    """One `elements.csv` with every row, its barred ones included and marked in `barred`: only this module sees
    those rows (`read_elements` and `load_records` drop them)."""
    _check_extract(path)  # never a held or marked file (module docstring)
    text = path.read_text(encoding="utf-8", errors="replace")
    rows = []
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        return pd.DataFrame(columns=[*COLUMNS, "barred"])
    header = [h.strip() for h in header]
    try:
        for r in reader:
            if len(r) == len(header):
                rows.append(r)
    except csv.Error:  # an unterminated quote at the end of a file still being written
        pass
    raw = pd.DataFrame(rows, columns=header)
    if "record_id" not in raw:
        raw["record_id"] = ""
    barred = _barred(raw, rules)  # over the file's own columns, before any is dropped or made numeric
    df = raw.reindex(columns=COLUMNS, fill_value="").copy()
    for c in df.columns:
        df[c] = df[c].astype(str).str.strip()
    for c in NUMERIC:
        df[c] = pd.to_numeric(df[c].str.replace(",", ""), errors="coerce")
    df["barred"] = barred
    return df[df.record_id != ""].drop_duplicates("record_id", keep="last").reset_index(drop=True)


def _counts(reasons: pd.Series) -> dict[str, int]:
    return {k: int(v) for k, v in reasons[reasons != ""].value_counts().sort_index().items()}


def read_elements(path: Path | str, rules: RecordRules) -> pd.DataFrame:
    """One `elements.csv`, tolerant of a partial tail (a collector flushing mid-row) and of missing columns, without
    its barred rows (module docstring); `attrs["barred"]` counts them by reason."""
    df = _read(Path(path), rules)
    out = df[df.barred == ""].drop(columns="barred").reset_index(drop=True)
    out.attrs["barred"] = _counts(df.barred)
    return out


def kv_levels(kv: str) -> tuple[float, ...]:
    """'345' → (345,), '345/138' → (345, 138); unparseable → ()."""
    out = []
    for tok in str(kv).replace("kV", "").split("/"):
        try:
            out.append(float(tok.strip()))
        except ValueError:
            continue
    return tuple(out)


def load_records(dirs: Sequence[Path], rules: RecordRules) -> pd.DataFrame:
    """Every row of `dirs` (in precedence order) but the barred ones (module docstring), with `dataset`, `kv_hi`,
    `kv_lo`, `dup_of`, `applied` (may enter the model), `skip` (why not), `floor` and `minimum`. `attrs["barred"]` is
    {dataset: {reason: rows}} for the rows dropped: counts only."""
    frames = []
    for d in dirs:
        df = _read(Path(d) / EXTRACT / ELEMENTS, rules)
        df.insert(0, "dataset", Path(d).name)
        frames.append(df)
    if not frames:
        empty = pd.DataFrame(columns=FRAME_COLUMNS)
        empty = empty.astype({"applied": bool, "kv_hi": float, "kv_lo": float})  # typed: masks on it stay masks
        empty.attrs["barred"] = {}
        return empty
    df = pd.concat(frames, ignore_index=True)
    # re-quotes are paired over every row, the barred ones too: a station's equal units
    # are matched one for one in file order, so a barred unit still takes the earlier unit it re-quotes; a kept row
    # never names a barred one, since every later row quoting a barred element is barred with it
    df["dup_of"] = _requoted(df, rules.requote_kinds)
    df["barred"] = _requotes_barred(df, rules.requote_kinds)  # a later dataset's re-quote of a barred row is barred too
    barred = {ds: _counts(x.barred) for ds, x in df.groupby("dataset", sort=False) if (x.barred != "").any()}
    df = df[df.barred == ""].drop(columns="barred").reset_index(drop=True)
    lv = df.kv.map(kv_levels)
    df["kv_hi"] = lv.map(lambda t: max(t) if t else np.nan)
    df["kv_lo"] = lv.map(lambda t: min(t) if t else np.nan)
    df["element_type"] = df.element_type.str.lower()
    df["status"] = df.status.str.lower()
    skip = pd.Series("", index=df.index, dtype=object)
    skip[~df.confidence.str.lower().isin(CONFIDENCE)] = "malformed: its columns do not line up with the record format"
    skip[(skip == "") & ~df.status.isin(list(APPLIED_STATUS))] = "status " + df.status
    if rules.echo is not None:
        rx = _rx(rules.echo)
        echo = df.rating_basis.str.contains(rx) | df.source_url.str.contains(rx) | df.source_title.str.contains(rx)
        skip[(skip == "") & echo] = rules.echo_reason
    rated = df.rating_normal_mva.notna() | df.rating_emergency_mva.notna() | df.rating_amps.notna()
    skip[(skip == "") & rated & df.rating_basis.str.contains(DERIVED)] = \
        "derived: a collector's conductor calculation, not a filed rating (the model derives its own)"
    minimum = df.rating_basis.str.contains(MINIMUM) | (df.rating_basis.str.contains(UNSTATED) & df.quote.str.contains(MINIMUM))
    df["minimum"] = rated & minimum
    skip[(skip == "") & df.minimum & (df.status != "existing")] = "minimum: a design target of an element not known built"
    skip[(skip == "") & (df.dup_of != "")] = "duplicate: re-quotes " + df.dup_of
    df["skip"] = skip
    df["applied"] = skip == ""
    mva = df.rating_normal_mva.fillna(df.rating_emergency_mva)
    df["floor"] = mva.round().isin(list(rules.floor_mva)) | df.rating_amps.round().isin(list(rules.floor_amps))
    df.attrs["barred"] = barred
    return df


def _element_keys(df: pd.DataFrame, kinds: Sequence[str]) -> dict:
    """Row label → the element a row of a re-quoting kind quotes, as `_requoted` matches it: ("line", circuit, kV,
    length) or ("transformer", row name, kV, MVA). Any other row, and one without a circuit or row name, has no entry."""
    out: dict = {}
    requoting, kind = df.source_kind.isin(list(kinds)), df.element_type.str.lower()
    f = df[requoting & (kind == "line")]
    for i, c, kv, mi in zip(f.index, f.circuit_id.str.upper(), f.kv, f.length_mi.round(2).fillna(-1)):
        if c:
            out[i] = ("line", c, kv, mi)
    x = df[requoting & (kind == "transformer") & df.xfmr_mva.notna()]
    for i, n, kv, mva in zip(x.index, x.quote.str.split("|").str[0].str.strip().str.upper(), x.kv, x.xfmr_mva.round(1)):
        if n:
            out[i] = ("transformer", n, kv, mva)
    return out


def _requotes_barred(df: pd.DataFrame, kinds: Sequence[str]) -> pd.Series:
    """`barred`, extended to every later dataset's row that quotes the same element as a barred row: a re-quote carries
    the barred row's values, however many datasets repeat it (not matched one for one as `dup_of` is) and whatever its
    own id."""
    out = df.barred.copy()
    key = _element_keys(df, kinds)
    order = {ds: n for n, ds in enumerate(dict.fromkeys(df.dataset))}
    first: dict = {}  # element → (the earliest dataset barring it, why)
    for i, ds, why in zip(df.index, df.dataset, df.barred):
        k = key.get(i)
        if k is not None and why and (k not in first or order[ds] < first[k][0]):
            first[k] = (order[ds], why)
    for i, ds, why in zip(df.index, df.dataset, df.barred):
        k = key.get(i)
        if k is not None and not why and k in first and order[ds] > first[k][0]:
            out[i] = first[k][1]
    return out


def _requoted(df: pd.DataFrame, kinds: Sequence[str]) -> pd.Series:
    """For rows of a re-quoting source kind that repeat such a row of an earlier dataset, the earlier row's id; ''
    otherwise. A line repeats one with the same circuit, kV and length; a transformer one with the same row name (the
    quote's first field), kV and MVA, matched one for one (a station's equal units are separate rows, so two re-quoted
    units take two earlier rows). Rows within one dataset are never compared."""
    out = pd.Series("", index=df.index, dtype=object)
    requoting, kind = df.source_kind.isin(list(kinds)), df.element_type.str.lower()
    f = df[requoting & (kind == "line")]
    keys = list(zip(f.circuit_id.str.upper(), f.kv, f.length_mi.round(2).fillna(-1)))
    seen: dict = {}
    for ds in dict.fromkeys(f.dataset):
        mine: dict = {}
        for i, k, rid, d in zip(f.index, keys, f.record_id, f.dataset):
            if d != ds:
                continue
            if k[0] and k in seen:
                out[i] = seen[k]
            mine.setdefault(k, rid)
        for k, rid in mine.items():
            seen.setdefault(k, rid)
    x = df[requoting & (kind == "transformer") & df.xfmr_mva.notna()]
    xkeys = list(zip(x.quote.str.split("|").str[0].str.strip().str.upper(), x.kv, x.xfmr_mva.round(1)))
    earlier: dict = {}  # key → the earlier datasets' row ids not yet taken
    for ds in dict.fromkeys(x.dataset):
        mine = {}
        for i, k, rid, d in zip(x.index, xkeys, x.record_id, x.dataset):
            if d != ds:
                continue
            if k[0] and earlier.get(k):
                out[i] = earlier[k].pop(0)
            else:
                mine.setdefault(k, []).append(rid)
        for k, rids in mine.items():
            earlier.setdefault(k, []).extend(rids)
    return out


def filed_rank(r, rules: RecordRules) -> tuple[int, str]:
    """Strength of a filed rating (1 strongest): the first of `rules.rank` that matches, else `rules.default_rank`
    labelled by the record's source kind."""
    for rule in rules.rank:
        if rule.matches(r):
            return rule.rank, rule.label
    return rules.default_rank, f"{r.source_kind} document"


def filed_mva(r) -> tuple[float | None, float | None, str]:
    """(normal, emergency) MVA per circuit a record states, from MVA or amps at its kV, and the basis text. A basis
    that states the total of several circuits ("total capacity of both circuits", "combined ... capacity") is divided
    by the record's circuit count ("both" or "double-circuit" says two where no count is filed)."""
    n = r.rating_normal_mva if pd.notna(r.rating_normal_mva) else None
    e = r.rating_emergency_mva if pd.notna(r.rating_emergency_mva) else None
    basis = str(r.rating_basis or "")
    if n is None and e is None and pd.notna(r.rating_amps) and pd.notna(r.kv_hi):
        mva = float(np.sqrt(3) * r.kv_hi * r.rating_amps / 1000.0)
        if re.search(r"emerg|2.hour|15.min", basis, re.I):
            e = mva
        else:
            n = mva
        basis = (basis + "; " if basis else "") + f"{r.rating_amps:,.0f} A at {r.kv_hi:.0f} kV"
    if TOTAL.search(str(r.rating_basis or "")) and (n is not None or e is not None):
        nc = int(r.circuits) if pd.notna(r.circuits) and r.circuits >= 2 else (2 if BOTH.search(basis) else 1)
        if nc > 1:
            basis += f"; the total {n if n is not None else e:,.0f} MVA over {nc} circuits"
            n, e = (n / nc if n is not None else None), (e / nc if e is not None else None)
    return n, e, basis


def xfmr_pair(kv: str, kv_class) -> tuple[float, float] | None:
    """A transformer's two model voltage classes: the two highest levels ≥ 60 kV, each through the market's
    `kv_class(volts)`; None when fewer than two distinct classes remain."""
    lv = sorted((v for v in kv_levels(kv) if v >= 60.0), reverse=True)[:2]
    if len(lv) < 2:
        return None
    hi, lo = kv_class(lv[0] * 1000), kv_class(lv[1] * 1000)
    return (hi, lo) if hi is not None and lo is not None and hi != lo else None


__all__ = ["APPLIED_STATUS", "COLUMNS", "CONFIDENCE", "ELEMENTS", "EXTRACT", "NUMERIC", "RankRule", "RecordRules",
           "dataset_dirs", "filed_mva", "filed_rank", "kv_levels", "load_records", "read_elements", "xfmr_pair"]
