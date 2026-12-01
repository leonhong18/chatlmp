# The Markets view (UI extension)

A UI extension of the Chat LMP core's frontend (the core's `docs/extending.md`, "UI extensions"): one view, **Markets**,
owned by chatlmp-markets, for every market on the shared method. It has a market
switcher, a day, and the generic panels. Each panel reads a `markets.*` op through `POST /api/markets/op/<name>`
(`src/chatlmp_markets/api.py`), so the view shows exactly what agents get from the CLI and MCP, refusals included.

```sh
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext scripts/dev      # at the repository root: the core with this view
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/pjm/frontend-ext scripts/dev   # with PJM's sections
```

A market package's extension (`markets/pjm`, `markets/miso`, `markets/spp`, `markets/nyiso`, `markets/caiso` and
`markets/ieso` each have one, in its `frontend-ext/`) is listed after this one.

**What a browser has checked.** The markets' smoke extension (`markets/common/e2e/smoke_ext.py`, loaded with
`CHATLMP_E2E_EXT`) opens the Markets view in all six theme × mode combinations and checks that every panel of every
installed market shows its content or its refusal, never an error or a spinner left running, on a sandbox with no
market files. So the panels' refusals and the Reserves panel (drawn from the market definitions) are browser-checked;
how a panel draws a market's own data is not yet, since no invented files are filed into the smoke's sandbox. It also
checks the typecheck, `test:ext`, and each panel rendered without a browser ("The marks check", below).

### Views and tools

One name and one key each, checked by `tests/test_ui_markets.py` against the core's own table (the core's
`tests/test_ui_names.py` rules): no key twice, none the shell handles.

| Name | Key | Kind | What it shows |
|---|---|---|---|
| **Markets** | `6` | view | every loaded market: price components, constraints, losses, reserves and the back-cast scoreboard |

**Why a digit.** The letters belong to the core: its views, its tools and the shell's own keys. The digits other than
`0` are free, so this view takes `6`. A market package gets a view or key of its own only by an
explicit exception recorded in this table. Its content goes into these panels instead.

## Panels

| Panel | Op | What it shows |
|---|---|---|
| Prices | `markets.decompose` | E0 on the day: the identity, one energy price per area, the aggregates; the energy price by interval (click to pick one) and every location's components at it |
| Constraints | `markets.constraints` | binding constraints by shadow-price mass; a shadow price a penalty band set is flagged, so it is never read as redispatch cost |
| Losses | `markets.losses` | ℓ per location against the area's reference, as a map layer where the node registry gives coordinates, and the largest |
| Reserves | `markets.params` (+ the definition) | each requirement set's requirements: products, sense, kind, the quantity on the day with its citation |
| Scoreboard | `markets.backcast --stored` | one rung's scores by metric and hour class, against the ladder's bars; the view never starts a re-clear |

A panel whose data the market's package does not give yet is still offered (its tab is marked `·`), and says what is
missing and which `MarketData` member would give it.

## What the panels label

Every money figure is written with `money(v, currency)` and every unit with `perMwh(currency)` (`panels/common.tsx`),
from the `currency` of the result it belongs to: never `F.usd`, never a literal `$/MWh`. A refusal's heading comes from
`details.cause`: `no_member` says the package lacks it and keeps the developer's hint, `no_data` shows the market's own
reason. An expected refusal (`unavailable`, `not_found`) answers 200 with the error document, because a browser logs every
4xx as a console error. A market's own route gets the same behaviour from `chatlmp_markets.api.view_status`.

## Market sections

A market package adds to a panel through the core's `registerPanelSection`, with `tool: 'markets'` and an id
`<market>:<panel>:<name>`; the id `*:<panel>:<name>` shows for every market. Sections
render after the panel's generic content, in `order`. The core's `@chatlmp/*` alias does not reach one extension from
another, so a section reads the view's state from the URL, which `state.ts` keeps current: `?market=`, `?mday=` and
`?mpanel=` (`new URLSearchParams(location.search).get('mday')`). The panel re-renders its sections when they change.

**The invented-data mark.** Every generic panel shows its result's `synthetic` warning, `issues`, `market_notes` and the
`credit` its market's terms require above its content (`panels/common.tsx`, `Marks` inside `Answered`; the credit once,
not again when a market note already says it), and the view puts a banner above every panel when the
market's archive is marked invented (`markets list`'s `synthetic`; `InventedData` in `markets.tsx`).
A section sits under that banner, but a section that runs an op of its own must show that result's `synthetic` itself:
it cannot import `Marks`.

**The marks check** holds this by rendering (`kit/marks.mjs`, through `chatlmp_markets.testing.ui_marks`; no browser,
no DOM, no network): each generic panel and each section registered for a market, on its own, with every request
answered by a document marked invented (each document's marks name its op), and `missing_marks` names each piece that
read one and does not show that document's mark, and each request it had no answer for. Answers are keyed by op name
for any op route, this view's `/api/markets/op/<name>` and a package's own `/api/<route>/op/<name>` alike. This
package's `tests/test_ui_marks.py` runs it on the generic panels; a market package runs it on its own sections, with
this extension's directory (the same export its typecheck uses) and its own op documents:

```python
from chatlmp_markets import testing as kit

row = <markets list --market pjm>["markets"][0]                  # the market as the view reads it
got = kit.ui_marks(CORE / "frontend", markets_ui, also=[EXT], market=row, day="2026-01-05",
                   answers={"pjm.reserves": <that op's document>, "markets.decompose": <...>})
assert not kit.missing_marks(got), kit.missing_marks(got)        # every section that read a result shows its mark
```

```tsx
// markets/pjm/frontend-ext/sections.tsx (listed after this extension in CHATLMP_UI_EXT)
import { registerPanelSection } from '@chatlmp/ext/providers'
registerPanelSection({ id: 'pjm:reserves:requirement-sets', tool: 'markets', order: 10, Component: Reserves })
```

`registerColorMode`, `registerMapProvider` and `registerCaseKind` take a market's map content and case kinds, as the
core's provider list describes.

## Checking it

From the repository root (the core is the workspace's root, so its frontend is `frontend/`):

```sh
npm --prefix frontend ci
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext npm --prefix frontend run typecheck
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext npm --prefix frontend run test:ext
```

`uv run --package chatlmp-markets pytest markets/common/tests/test_ui_markets.py` runs both when the core's frontend
is installed (`frontend/node_modules`), and checks the keymap either way.
