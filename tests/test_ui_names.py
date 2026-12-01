"""One name per thing (U2): every view and tool has one title and one key, used identically by the rail, the view
switch, the find box, the keyboard map, the welcome view (all read the registries) and the README's "Views and tools"
table. This compares the frontend registries with that table and checks that no two things share a key.

The registries are read from several roots and the table from several documents. The core's own are its frontend and
its README; a plug-in package with a UI extension (CHATLMP_UI_EXT, docs/extending.md "UI extensions") runs these
checks from its own suite with its extension added to `EXTENSIONS` and its README's table to `TABLES`, so the union of
the roots must match the union of the tables, and no key is used twice across them."""
import re
import sys
from pathlib import Path

COMPONENT = "ui"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
HEADING = "### Views and tools"
# Where views and tools register: the core's `pages/` and `tools/`, then every .tsx file of each UI extension root
# listed here (none in the core; a root that is not there is skipped).
EXTENSIONS: list[Path] = []
# The "Views and tools" tables, as (document, heading); one that is not there is skipped.
TABLES = [(ROOT / "README.md", HEADING)]
# keys the shell itself handles (ui/App.tsx useKeys): solve AC/DC, flow, line colouring, contour, theme, mode, fit, panel,
# inspector, find, keyboard map (the edit list has the top bar's button; Z is the Build tool, whose panel shows it)
SHELL_KEYS = {"a", "d", "f", "k", "v", "y", "m", "0", "[", "]", "/", "?"}


def _blocks(text: str, fn: str) -> list[str]:
    out = []
    for m in re.finditer(rf"{fn}\(\{{", text):
        depth, i = 0, m.end() - 1
        for j in range(i, len(text)):
            depth += {"{": 1, "}": -1}.get(text[j], 0)
            if depth == 0:
                out.append(text[i:j + 1])
                break
    return out


def _field(block: str, name: str) -> str:
    m = re.search(rf"\b{name}: (['\"])(.*?)\1", block)
    assert m, f"{name} missing in {block[:80]}"
    return m.group(2)


def sources() -> list[Path]:
    """Every file a view or tool may register in: the core's pages and tools, then each extension root's .tsx files."""
    files = [*sorted((SRC / "pages").glob("*.tsx")), *sorted((SRC / "tools").glob("*.tsx"))]
    return files + [f for d in EXTENSIONS if d.is_dir() for f in sorted(d.rglob("*.tsx"))]


def registry() -> list[dict]:
    shell = (SRC / "pages" / "shell.tsx").read_text()
    net = re.search(r"\{ id: 'network', title: '([^']+)', key: '(\w)'", shell)
    things = [{"id": "network", "title": net.group(1), "key": net.group(2), "kind": "view"}]
    for f in sources():
        text = f.read_text()
        for kind, fn in (("view", "registerPage"), ("tool", "registerTool")):
            for b in _blocks(text, fn):
                things.append({"id": _field(b, "id"), "title": _field(b, "title"), "key": _field(b, "key"), "kind": kind})
    return things


def table_rows(text: str, heading: str) -> list[dict]:
    """The rows of one "Views and tools" table: the section under `heading`, up to the next heading."""
    sec = text.split(heading, 1)[1].split("\n#", 1)[0]
    rows = []
    for line in sec.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[0].startswith("**"):
            rows.append({"title": cells[0].strip("*"), "key": cells[1].strip("`").lower(), "kind": cells[2]})
    return rows


def readme_table() -> list[dict]:
    """Every table's rows, in order (a thing listed in two tables is listed twice, and the check says so)."""
    return [r for doc, heading in TABLES if doc.is_file() and heading in doc.read_text()
            for r in table_rows(doc.read_text(), heading)]


def test_every_view_and_tool_is_in_the_readme_table_with_its_key():
    reg = {(t["title"], t["key"], t["kind"]) for t in registry()}
    rows = [(r["title"], r["key"], r["kind"]) for r in readme_table()]
    table = set(rows)
    assert reg == table, f"only in the code: {sorted(reg - table)}; only in the README: {sorted(table - reg)}"
    assert len(rows) == len(table), f"listed twice: {sorted({r for r in rows if rows.count(r) > 1})}"


def test_several_roots_and_tables_add_up(tmp_path, monkeypatch):
    """A second registry root (a UI extension) and a second table (its repository's README) are read alongside the
    core's: the extension's tool must be in some table, and a table row needs a registration in some root."""
    ext, doc = tmp_path / "ext", tmp_path / "EXT.md"
    (ext / "tools").mkdir(parents=True)
    (ext / "tools" / "queue.tsx").write_text("registerTool({ id: 'queue', title: 'Interconnection queue', key: 'q' })")
    me = sys.modules[__name__]
    monkeypatch.setattr(me, "EXTENSIONS", [*EXTENSIONS, ext])
    assert ("Interconnection queue", "q", "tool") in {(t["title"], t["key"], t["kind"]) for t in registry()}
    doc.write_text("# Ext\n\n### Views and tools\n\n| Name | Key | Kind |\n|---|---|---|\n"
                   "| **Interconnection queue** | `Q` | tool |\n\n## Next\n")
    monkeypatch.setattr(me, "TABLES", [*TABLES, (doc, "### Views and tools")])
    assert ("Interconnection queue", "q", "tool") in {(r["title"], r["key"], r["kind"]) for r in readme_table()}
    test_every_view_and_tool_is_in_the_readme_table_with_its_key()


def test_keys_are_unique_and_clear_of_the_shell():
    things = registry()
    keys = [t["key"] for t in things]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    assert not dupes, f"keys used twice: {[(t['title'], t['key']) for t in things if t['key'] in dupes]}"
    clash = [(t["title"], t["key"]) for t in things if t["key"] in SHELL_KEYS]
    assert not clash, f"keys the shell already handles: {clash}"
    titles = [t["title"] for t in things]
    assert len(titles) == len(set(titles))


def tour_names(text: str, heading: str = HEADING) -> list[tuple[str, str]]:
    """(title, key) for every view or tool a README's tour names: "**Title** (K" in its tables and "### Title (K)" in
    its headings, everywhere but the "Views and tools" table itself."""
    head, rest = text.split(heading, 1)
    text = head + (rest.split("\n## ", 1)[1] if "\n## " in rest else "")
    found = re.findall(r"\*\*([A-Z][\w -]*)\*\* \(([A-Z0-9])[,)]", text)
    for line in re.findall(r"^### (.*)$", text, re.M):
        found += re.findall(r"([A-Z][\w-]*(?: [\w-]+)*) \(([A-Z])\)", line)
    return found


def tour_problems(found: list[tuple[str, str]]) -> list[str]:
    """Each tour name that is not a view or tool title, or gives it another key than the app does."""
    by_title = {t["title"]: t["key"].upper() for t in registry()}
    return [f"names {title!r} ({key}), which is not a view or tool title" if title not in by_title else
            f"gives {title} the key {key}; the app uses {by_title[title]}"
            for title, key in found if by_title.get(title) != key]


def test_the_tour_uses_the_same_names_and_keys():
    """The README tour names tools and pages as "**Title** (K" in its tables and "### Title (K)" in its headings."""
    found = tour_names((ROOT / "README.md").read_text())
    assert len(found) >= 10, f"the tour names too few tools and pages: {found}"
    assert tour_problems(found) == []
