"""Reading report files into a grid of cells, and the helpers every adapter shares.

Three containers are read: CSV, legacy Excel `.xls` (BIFF8 in an OLE2 compound file) and `.xlsx`; the Readers' Guides
name the container of each report they document. The guides' layouts put title lines (report name, market date,
publish date) above the header row, so an adapter never trusts a line number: `find_header` looks for the row that
holds the columns it needs, and `Columns` maps names to positions, so a reordered file parses the same.

Cells come back as `str`, `float`, `int`, `datetime` or None (empty). Excel serial dates are converted by `as_day`
whether or not the workbook marks the cell as a date.
"""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

Cell = str | float | int | datetime | None
Grid = list[list[Cell]]


class FormatError(ValueError):
    """A file that does not have the layout its product's adapter expects: names the file and what is wrong."""

    def __init__(self, name: str, why: str):
        super().__init__(f"{name}: {why}")
        self.name = name
        self.why = why


# ---- containers --------------------------------------------------------------------------------------------------
def read_csv_text(text: str) -> Grid:
    rows: Grid = []
    for row in csv.reader(io.StringIO(text)):
        rows.append([c if c.strip() != "" else None for c in row])
    return rows


def read_csv(data: bytes, name: str) -> Grid:
    """A CSV report. One that does not end with a line break is taken as cut short (mid-row, where a cut number would
    still parse as a different number) and is refused."""
    if data and not data.endswith(b"\n"):
        raise FormatError(name, "the file does not end with a line break (truncated?)")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp1252")  # a file saved in Windows-1252
        except UnicodeDecodeError as e:
            raise FormatError(name, f"not text in UTF-8 or Windows-1252 ({e})") from e
    try:
        return read_csv_text(text)
    except csv.Error as e:
        raise FormatError(name, f"not a readable CSV ({e})") from e


def read_xls(data: bytes, name: str, sheet: int | str = 0) -> Grid:
    """One sheet of an .xls workbook. An Excel error cell (#N/A, #DIV/0!, ...) is refused: xlrd gives its error code
    as an int, which would read as a number. A boolean cell comes back as a bool, which `num` refuses."""
    return xls_book(data, name, [sheet])[0]


def xls_book(data: bytes, name: str, sheets: Sequence[int | str] | None = None) -> list[Grid]:
    """Sheets of an .xls workbook (every sheet, in order, when `sheets` is None), read as `read_xls` reads one."""
    import xlrd

    try:  # xlrd raises its own XLRDError, struct.error, AssertionError, IndexError ... on a damaged file
        book = xlrd.open_workbook(file_contents=data, logfile=io.StringIO())
        names = book.sheet_names()
        for sheet in sheets if sheets is not None else ():
            if isinstance(sheet, str) and sheet not in names or isinstance(sheet, int) and not 0 <= sheet < len(names):
                raise FormatError(name, f"no sheet {sheet!r} (has {names})")
        picked = [book.sheet_by_name(s) if isinstance(s, str) else book.sheet_by_index(s)
                  for s in (sheets if sheets is not None else range(len(names)))]
    except FormatError:
        raise
    except Exception as e:
        raise FormatError(name, f"not a readable .xls workbook ({type(e).__name__}: {e})") from e
    return [_xls_grid(sh, name) for sh in picked]


def _xls_grid(sh, name: str) -> Grid:
    import xlrd

    out: Grid = []
    for r in range(sh.nrows):
        row: list[Cell] = []
        for c in range(sh.ncols):
            t, v = sh.cell_type(r, c), sh.cell_value(r, c)
            if t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) or (isinstance(v, str) and v.strip() == ""):
                row.append(None)
            elif t == xlrd.XL_CELL_DATE:
                row.append(float(v))  # kept as the serial: as_day/as_stamp convert it
            elif t == xlrd.XL_CELL_ERROR:
                code = xlrd.error_text_from_code.get(v, f"error code {v}")
                raise FormatError(name, f"sheet {sh.name!r} row {r + 1} column {c + 1}: an Excel error cell ({code}) "
                                        "where a value is published")
            elif t == xlrd.XL_CELL_BOOLEAN:
                row.append(bool(v))
            else:
                row.append(v)
        out.append(row)
    return out


def xls_sheets(data: bytes, name: str) -> list[str]:
    import xlrd

    try:
        return xlrd.open_workbook(file_contents=data, on_demand=True, logfile=io.StringIO()).sheet_names()
    except Exception as e:
        raise FormatError(name, f"not a readable .xls workbook ({type(e).__name__}: {e})") from e


def read_xlsx(data: bytes, name: str, sheet: int | str = 0) -> Grid:
    book = xlsx_book(data, name)
    return book[_sheet_name(book, sheet, name)]


def xlsx_book(data: bytes, name: str) -> dict[str, Grid]:
    """Every sheet of an .xlsx workbook, by name, in workbook order."""
    import warnings

    import openpyxl

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # openpyxl warns about a workbook without a default style
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        out = {}
        for ws in wb.worksheets:
            rows: Grid = []
            for r in ws.iter_rows(values_only=True):
                rows.append([None if (v is None or (isinstance(v, str) and v.strip() == "")) else v for v in r])
            out[ws.title] = rows
        wb.close()
    except Exception as e:  # a damaged zip or sheet XML: BadZipFile, KeyError, EOFError, XML parse errors, ...
        raise FormatError(name, f"not a readable .xlsx workbook ({type(e).__name__}: {e})") from e
    return out


def _sheet_name(book: Mapping[str, Grid], sheet: int | str, name: str) -> str:
    names = list(book)
    if isinstance(sheet, int):
        if not 0 <= sheet < len(names):
            raise FormatError(name, f"no sheet {sheet}")
        return names[sheet]
    if sheet not in book:
        raise FormatError(name, f"no sheet {sheet!r} (has {names})")
    return sheet


def zip_member(data: bytes, name: str, suffix: str = ".csv") -> tuple[str, bytes]:
    """The one member of a zip whose name ends with `suffix` (case-insensitive)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members = [n for n in z.namelist() if n.lower().endswith(suffix)]
            if len(members) != 1:
                raise FormatError(name, f"expected one {suffix} member, found {members}")
            return members[0], z.read(members[0])
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError, NotImplementedError) as e:  # a damaged zip
        raise FormatError(name, f"not a whole zip file ({e})") from e


# ---- the invented-data mark ----------------------------------------------------------------------------------------
# Every invented file this package writes (the committed fixtures, `tests/fixtures/miso_synth.py`; the synthetic world,
# `miso_world.py`) carries this text once, in a title cell or line or a JSON key. A MISO file has no reason to hold it,
# so a real download has none.
INVENTED = "CHATLMP-INVENTED-DATA"


_MARK_END = re.compile(r'[\r\n<",)]')  # where the mark's text ends: a line, an XML tag, a quote, a CSV cell


def invented(data: bytes, name: str) -> str | None:
    """The text of Chat LMP's invented-data mark (`INVENTED` and the words after it, to the end of its cell, line,
    string or bracket), or None when the file has none. Read by container: an `.xlsx` workbook or a `.zip` member by
    member (compressed), an `.xls` cell by cell (BIFF8 may hold a string as UTF-16), any other file as its bytes. A
    container that cannot be opened has no mark here; its parser says why it cannot be read."""
    def text_at(s: str) -> str:
        s = s[s.index(INVENTED):]
        m = _MARK_END.search(s)
        return (s[:m.start()] if m else s).strip()[:300]

    suffix = name.lower().rsplit(".", 1)[-1]
    if suffix == "xls":
        try:
            for grid in xls_book(data, name):
                for row in grid:
                    for c in row:
                        if isinstance(c, str) and INVENTED in c:
                            return text_at(c)
        except FormatError:
            return None
        return None
    token = INVENTED.encode()

    def found(b: bytes) -> str | None:
        at = b.find(token)
        return text_at(b[at:at + 400].decode("utf-8", errors="replace")) if at >= 0 else None

    if suffix not in ("xlsx", "zip"):
        return found(data)
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except Exception:  # noqa: BLE001 - not a zip: the product's parser says why
        return None
    with z:
        for i in z.infolist():  # each member streamed in chunks (a member may be large)
            if i.is_dir():
                continue
            try:
                with z.open(i) as f:
                    buf = b""
                    while chunk := f.read(1 << 20):
                        buf += chunk
                        at = buf.find(token)
                        if at >= 0:  # the mark's words may run past this chunk: read on a little
                            return found(buf[at:] + f.read(400))
                        buf = buf[-(len(token) - 1):]  # a mark cut by the chunk's end is found in the next
            except Exception:  # noqa: BLE001 - a member no reader opens (encrypted, an unsupported method, damaged):
                continue       # passed over; the product's parser reads its own member and says why it cannot
    return None


def load_bytes(source: Path | str | bytes, name: str | None = None) -> tuple[bytes, str]:
    if isinstance(source, (bytes, bytearray)):
        if not name:
            raise ValueError("parsing bytes needs the file's name (it identifies the product)")
        return bytes(source), name
    p = Path(source)
    return p.read_bytes(), name or p.name


# ---- cells -------------------------------------------------------------------------------------------------------
_SPACE = re.compile(r"\s+")


def norm(cell: Cell) -> str:
    """A header cell compared loosely: trimmed, single-spaced, lower case."""
    if cell is None:
        return ""
    return _SPACE.sub(" ", str(cell)).strip().lower()


def text(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return str(cell).strip()


def num(cell: Cell, name: str, where: str, blank_ok: bool = False) -> float | None:
    """A published number: '0.5', '-1.00', 12, 1e3. Blank is None when `blank_ok`, else an error. A number that is
    not finite ('nan', 'inf', '1e999') is refused: no price is, and one would pass every check as a price."""
    if cell is None:
        if blank_ok:
            return None
        raise FormatError(name, f"{where}: empty where a number is required")
    if isinstance(cell, bool):
        raise FormatError(name, f"{where}: {cell!r} is not a number")
    if isinstance(cell, (int, float)):
        v = float(cell)
    else:
        s = str(cell).strip().replace(",", "")
        if s in ("", "-") and blank_ok:
            return None
        try:
            v = float(s)
        except ValueError:
            raise FormatError(name, f"{where}: {cell!r} is not a number") from None
    if not math.isfinite(v):
        raise FormatError(name, f"{where}: {cell!r} is not a finite number")
    return v


_EXCEL_EPOCH = datetime(1899, 12, 30)


def from_serial(v: float) -> datetime:
    return _EXCEL_EPOCH + timedelta(days=float(v))


_DAY_FORMATS = ("%m/%d/%Y", "%Y-%m-%d")  # the spellings the Readers' Guides' layouts show (mm/dd/yyyy) and ISO


def as_day(cell: Cell, name: str, where: str) -> date:
    """A date cell: a datetime, an Excel serial, or text in one of `_DAY_FORMATS`."""
    if isinstance(cell, datetime):
        return cell.date()
    if isinstance(cell, (int, float)) and not isinstance(cell, bool) and 20000 < cell < 80000:
        return from_serial(cell).date()
    s = text(cell)
    for f in _DAY_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise FormatError(name, f"{where}: {cell!r} is not a date")


_STAMP_FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                  "%Y-%m-%dT%H:%M:%S")


def as_stamp(cell: Cell, name: str, where: str) -> datetime:
    """A naive wall-clock timestamp: a datetime, an Excel serial, or text."""
    if isinstance(cell, datetime):
        return cell.replace(tzinfo=None, microsecond=0)
    if isinstance(cell, (int, float)) and not isinstance(cell, bool):
        t = from_serial(cell)
        return (t + timedelta(seconds=0.5)).replace(microsecond=0)  # serials carry float noise
    s = text(cell)
    for f in _STAMP_FORMATS:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise FormatError(name, f"{where}: {cell!r} is not a timestamp")


_DATE_IN_TEXT = re.compile(r"(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})")


def dates_in(cell: Cell) -> list[date]:
    """Every date written inside a title cell ('Market Date: 01/02/2030', 'Reporting Period: 01/01/2030 to
    01/07/2030'; invented examples)."""
    out = []
    for m in _DATE_IN_TEXT.findall(text(cell)):
        for f in _DAY_FORMATS:
            try:
                out.append(datetime.strptime(m, f).date())
                break
            except ValueError:
                pass
    return out


# ---- layout ------------------------------------------------------------------------------------------------------
def find_header(grid: Grid, required: Iterable[str], name: str, limit: int = 40) -> int:
    """The index of the first row (within `limit`) holding every `required` column name (compared with `norm`)."""
    want = {norm(r) for r in required}
    for i, row in enumerate(grid[:limit]):
        have = {norm(c) for c in row}
        if want <= have:
            return i
    raise FormatError(name, f"no header row with {sorted(want)} in the first {limit} lines")


def title_value(grid: Grid, label: str, stop: int) -> Cell:
    """The value after a title label ('Market Date:') in the lines above `stop`: the rest of the cell, else the
    next non-empty cell of that row."""
    lab = norm(label)
    for row in grid[:stop]:
        for j, c in enumerate(row):
            n = norm(c)
            if n.startswith(lab):
                rest = text(c)[len(label):].strip(" :")
                if rest:
                    return rest
                for c2 in row[j + 1:]:
                    if c2 is not None:
                        return c2
    return None


def title_dates(grid: Grid, label: str, stop: int) -> list[date]:
    v = title_value(grid, label, stop)
    if v is None:
        return []
    if isinstance(v, (int, float, datetime)):
        return [as_day(v, "", label)]
    return dates_in(v)


@dataclass(frozen=True)
class Columns:
    """Column positions by canonical name, from a header row. `aliases` gives each canonical name its accepted
    spellings (a trailing `*` makes a spelling a prefix); `required` must all be present, each exactly once."""

    index: Mapping[str, int]

    @classmethod
    def of(cls, header: Sequence[Cell], aliases: Mapping[str, Sequence[str]], required: Iterable[str],
           name: str) -> "Columns":
        pos: dict[str, list[int]] = {}
        normed = [norm(c) for c in header]
        for canon, spellings in aliases.items():
            keys = {norm(s) for s in spellings if not s.endswith("*")}
            prefixes = tuple(norm(s[:-1]) for s in spellings if s.endswith("*"))  # 'Branch Name*': a prefix
            hits = [j for j, n in enumerate(normed) if n and (n in keys or (prefixes and n.startswith(prefixes)))]
            if hits:
                pos[canon] = hits
        missing = [r for r in required if r not in pos]
        if missing:
            raise FormatError(name, f"header lacks {missing} (has {[text(c) for c in header if c is not None]})")
        dup = {k: v for k, v in pos.items() if len(v) > 1}
        if dup:
            raise FormatError(name, f"header repeats columns {sorted(dup)}")
        return cls({k: v[0] for k, v in pos.items()})

    def __contains__(self, k: str) -> bool:
        return k in self.index

    def get(self, row: Sequence[Cell], k: str) -> Cell:
        j = self.index.get(k)
        if j is None or j >= len(row):
            return None
        return row[j]


def _width(row: Sequence[Cell]) -> int:
    n = len(row)
    while n and row[n - 1] is None:
        n -= 1
    return n


def too_wide(row: Sequence[Cell], header: Sequence[Cell], name: str, where: str) -> None:
    """Refuse a row with more filled cells than its header has columns: a stray comma (an unquoted '1,234.56') moves
    every later value one column over, so each hour would read the next hour's price."""
    if _width(row) > _width(header):
        raise FormatError(name, f"{where}: {_width(row)} cells, the header has {_width(header)} (a stray comma or an "
                                "unquoted number with a thousands separator?)")


def is_blank(row: Sequence[Cell]) -> bool:
    return all(c is None for c in row)


def _key(row: Sequence[Cell]) -> list[str]:
    k = [norm(c) for c in row]
    while k and not k[-1]:
        k.pop()
    return k


def data_rows(grid: Grid, header: int) -> list[tuple[int, list[Cell]]]:
    """(line number, cells) of every row under `header` to the end of the file, skipping blank lines and a repeat of
    the header row itself. The Readers' Guides show no line after the rows, so none is skipped: a row that does not
    fit its reader is refused, never passed over."""
    out = []
    head = _key(grid[header])
    for i in range(header + 1, len(grid)):
        row = grid[i]
        if is_blank(row) or _key(row) == head:
            continue
        out.append((i, row))
    return out


HE_LABEL = re.compile(r"^he\s*0*(\d{1,2})$")


def hour_columns(header: Sequence[Cell], name: str, pattern: re.Pattern = HE_LABEL) -> dict[int, int]:
    """{hour ending: column} from labels like 'HE 1'. MISO's files are EST all year, so a day has exactly HE 1..24;
    23 or 25 hour columns mean a file in prevailing time, which is refused."""
    out: dict[int, int] = {}
    for j, c in enumerate(header):
        m = pattern.match(norm(c))
        if m:
            h = int(m.group(1))
            if h in out:
                raise FormatError(name, f"hour ending {h} appears twice in the header")
            out[h] = j
    want = set(range(1, 25))
    if set(out) != want:
        missing, extra = sorted(want - set(out)), sorted(set(out) - want)
        raise FormatError(name, f"hour columns must be HE 1..24 (EST, no daylight saving): missing {missing}, "
                                f"unexpected {extra}")
    return out
