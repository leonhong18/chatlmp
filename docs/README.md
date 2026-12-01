# Chat LMP documentation (the docs component)

This folder is Chat LMP's documentation: the guide, the deep dives, the architecture and the generated reference.
It also builds into a static site with MkDocs and the Material theme (`mkdocs.yml` at the repository root). The docs
are a component without a distribution: nothing installs them, and no code imports them. They document every
component in the order solver ← agent layer ← server ← UI and need some of them to build: the site's build hook reads
the product name from the solver (`chatlmp.brand`), and the reference pages are generated from the agent layer's
command registry and the server's OpenAPI document. Readers start at [index.md](index.md); this README is for working
on the docs, and the site leaves it out (`mkdocs.yml`).

## What is here

| Path | What it holds |
|---|---|
| [index.md](index.md) | the entry page: where to start for each kind of reader |
| `guide/` | getting started, the Texas2k tutorial, concepts, one page per tool and view, troubleshooting, the FAQ and the glossary |
| [architecture.md](architecture.md) | the components, the module map, how a request flows, the engines, data directories and environment variables |
| deep dives | one page per subject: [agents.md](agents.md), [pypsa.md](pypsa.md), [scopf.md](scopf.md), [import.md](import.md), [timeseries.md](timeseries.md), [extending.md](extending.md), [testing.md](testing.md), [security.md](security.md), [data.md](data.md) and more |
| `reference/` | generated, never edited by hand: the [CLI](reference/cli.md), the [MCP tools](reference/mcp.md) (and `mcp-tools.json`), the [HTTP API](reference/http.md) (and `openapi.json`) |
| [approximations.md](approximations.md) | the approximation lab's results, written by `python -m chatlmp.lab`; `approximations.json` links to the solver's packaged copy |
| `screenshots/` | the images the pages show, written as WebP by the browser smoke test (`tests/e2e/smoke.py --refresh-docs`) |
| `examples` | a link to the repository's `examples/` (sweep and tune specs, agent prompts), so pages can link into it |
| `design/` | superseded design notes, kept as the record |
| `hooks.py` | the MkDocs hook that sets the site name from the solver's `brand.py` |

## Build the site

The `docs` dependency group of the repository's `pyproject.toml` holds the tooling. From the checkout's root:

```
uv sync --group docs
uv run mkdocs build --strict                       # writes site/; a warning, such as a broken link, is an error
uv run mkdocs serve                                # http://127.0.0.1:8000, rebuilt on save
uv run python scripts/check_docs_links.py site     # every link in the built HTML, offline
```

`uv sync` installs the components with the group, which the build needs: the hook imports the solver. The
reference pages are checked in, so the site build generates nothing. After changing a command, a flag, a field
description or an endpoint, regenerate them from the agent layer and the server and commit what changes:

```
uv run python scripts/gen_reference.py
```

[docs-site.md](docs-site.md) has the details, the link checker's `--external` mode and the GitHub Pages deploy.

## Writing a page

- Link pages to each other with relative links (`[agents.md](agents.md#output-conventions)`); the strict build fails
  on a link to a page or anchor that does not exist.
- Add a new page to `nav` in `mkdocs.yml`, so the site lists it.
- A link to a file outside `docs/` that cannot be linked into it (the repository README, say) stays plain text, or
  the strict build breaks.
- Every image a page shows must exist, and every screenshot in `screenshots/` must be shown by some page.
- A page that describes engine behaviour points to [pypsa.md "The end state"](pypsa.md#the-end-state) rather than
  restating it.

## Tests

```
uv run pytest tests --component docs
```

These tests check the documentation against the code: the reference pages are current, the strict build passes,
every image resolves and every screenshot is used, and the claims the pages make (printed commands and results, the
lab's figures, the install instructions) match what the code does. They need the whole product installed, as in the workspace after
`uv sync --group docs`; the build test skips where MkDocs is not installed.

## See also

The repository's [README](../README.md) introduces the product, and
[architecture.md "Components"](architecture.md#components) describes every component. Each component has its own
README: the [solver](../packages/solver/README.md), the [agent layer](../packages/agent/README.md), the
[server](../packages/server/README.md) and the [UI](../frontend/README.md). (This page is left out of the site, so
these links outside `docs/` cannot break its build; a page of the site keeps such paths as plain text.)
