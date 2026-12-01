"""Link-check the site `mkdocs build` writes (docs/docs-site.md "Check links").

    uv run mkdocs build --strict
    uv run python scripts/check_docs_links.py site              # internal links only, offline
    uv run python scripts/check_docs_links.py site --external    # also fetches every http(s) link

`mkdocs build --strict` already catches a broken link between two source `.md` pages; this instead walks the
built HTML (every `<a href>` and `<img src>`) and resolves each target against the files the build actually
wrote, so it also catches a target excluded from the site (an `exclude_docs` page) or a bad path into a
non-Markdown asset (an image, `mcp-tools.json`, `openapi.json`, an `examples/` file). Internal links are checked
by resolving file paths, no server needed; `--external` additionally fetches every `http(s)` link (slower, and
only as reliable as the network, so it is not run in CI).
"""
from __future__ import annotations

import argparse
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit


class _LinkExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = "href" if tag in ("a", "link") else "src" if tag in ("img", "script") else None
        if attr is None:
            return
        for name, value in attrs:
            if name == attr and value:
                self.links.append(value)


def _extract(html_path: Path) -> list[str]:
    parser = _LinkExtractor()
    parser.feed(html_path.read_text(encoding="utf-8", errors="replace"))
    return parser.links


def _resolve_internal(site: Path, html_path: Path, href: str) -> Path | None:
    """The file on disk `href` (from a page at `html_path`) would have to be, or None if it isn't local."""
    target = urlsplit(href)
    if target.scheme or target.netloc:
        return None  # http(s)://, mailto:, etc.
    path = target.path
    if not path:
        return None  # a pure #fragment or ?query, same page
    base = site if path.startswith("/") else html_path.parent
    resolved = (base / path.lstrip("/")).resolve()
    if resolved.is_dir():
        resolved = resolved / "index.html"
    return resolved


def _check_external(url: str, timeout: float) -> str | None:
    """None if `url` resolves, else the error."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "check_docs_links"})
    try:
        urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 405):  # some hosts refuse HEAD or bot UAs but serve the page fine
            return None
        return f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - any failure is a reportable broken link
        return str(exc)
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("site_dir", nargs="?", default="site", help="the directory `mkdocs build` wrote (default: site)")
    parser.add_argument("--external", action="store_true", help="also fetch every http(s) link")
    parser.add_argument("--timeout", type=float, default=10.0, help="seconds per external fetch (default: 10)")
    args = parser.parse_args()

    site = Path(args.site_dir).resolve()
    if not site.is_dir():
        parser.error(f"{site} does not exist — run `uv run mkdocs build` first")

    html_files = sorted(site.rglob("*.html"))
    broken: list[tuple[Path, str, str]] = []
    external: set[str] = set()

    for html_path in html_files:
        for href in _extract(html_path):
            target = urlsplit(href)
            if target.scheme in ("http", "https"):
                external.add(href)
                continue
            if target.scheme or href.startswith(("mailto:", "tel:", "javascript:")):
                continue
            resolved = _resolve_internal(site, html_path, href)
            if resolved is not None and not resolved.is_file():
                broken.append((html_path.relative_to(site), href, "no file at " + str(resolved.relative_to(site))
                                if site in resolved.parents else "no file at " + str(resolved)))

    if args.external:
        for url in sorted(external):
            error = _check_external(url, args.timeout)
            if error:
                broken.append((Path("(external)"), url, error))

    for page, href, why in broken:
        print(f"{page}: {href} -> {why}", file=sys.stderr)

    checked = "internal and external" if args.external else "internal-only"
    print(f"{len(html_files)} pages, {len(external)} external links seen ({checked}), {len(broken)} broken")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
