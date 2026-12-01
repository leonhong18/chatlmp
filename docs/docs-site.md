# The documentation site

*Part of the [Chat LMP documentation](index.md).*

`docs/` doubles as a static site, built with [MkDocs](https://www.mkdocs.org/) and the
[Material](https://squidfunk.github.io/mkdocs-material/) theme (`mkdocs.yml` at the repo root). Material over its
newer, Rust-based successor Zensical: Zensical is pre-1.0 and does not yet carry Material's plugin surface or its
years of production use, and this is the project's first public-facing surface, so the mature choice wins. Moving
later is cheap — `mkdocs.yml` is a small, mostly theme-agnostic file.

The docs are a component of their own but not a distribution ([architecture.md](architecture.md#components)):
`docs/`, `mkdocs.yml` and the root `pyproject.toml`'s `docs` dependency group. The site build imports the solver (the
build hook reads the product name), and regenerating the reference pages needs the agent layer and the server
(`uv sync --group docs` installs all of them). `docs/README.md` is the component's README, for readers of the
repository, and is left out of the site with the build hook (`exclude_docs` in `mkdocs.yml`).

The generated reference (`docs/reference/`, from `scripts/gen_reference.py`) is checked in, so the site always ships
the current CLI, MCP tool and HTTP API surface alongside the guide; nothing is generated at site-build time.
`docs/design/` holds superseded design notes, kept as the record and listed under "Deep dives", not part of the
guide. The site name comes from `packages/solver/src/chatlmp/brand.py` at build time (`docs/hooks.py`), never
hard-coded in `mkdocs.yml`, so a product rename needs no docs-site change.

## Build it locally

```
uv sync --group docs
uv run mkdocs build --strict      # writes ./site/; --strict turns warnings (e.g. a broken internal link) into errors
uv run mkdocs serve                # http://127.0.0.1:8000, rebuilds on save
```

`tests/test_docs_site.py` runs the strict build as part of `uv run pytest` and fails if it takes a minute or more.
It skips unless the `docs` group is installed (`uv sync --group docs`).

## Check links

`uv run mkdocs build --strict` already fails on a broken *internal* link (one `.md` page linking to another that
does not exist, or to a page excluded from the build). To also check that nothing inside the built HTML — internal
or external — 404s:

```
uv run mkdocs build --strict
uv run python scripts/check_docs_links.py site
```

Internal links are checked offline, by resolving each `href` against the files the build actually produced.
External `http(s)` links are only checked with `--external` (it fetches every one, so it is slower and depends on
the network; not run in CI):

```
uv run python scripts/check_docs_links.py site --external
```

## GitHub Pages

`.github/workflows/pages.yml` builds the site on every push to `main` (`uv sync --group docs`, then the strict
build) and deploys it to GitHub Pages. Its actions are pinned to a release's commit, with the version beside it, and
it uses the same uv version as `ci.yml`.

Before the first push to `main`, turn Pages on for the repository: Settings → Pages → Source: **GitHub Actions**.
This is a one-time, manual repository setting, not part of the workflow. Until it is set, every run of the workflow
fails at its `configure-pages` step and nothing is deployed.
