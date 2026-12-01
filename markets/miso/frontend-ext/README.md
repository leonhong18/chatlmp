# MISO's sections of the Markets view (UI extension)

Loaded after chatlmp-markets' extension, which owns the one **Markets** view and its panels. This extension adds MISO's
sections through the core's `registerPanelSection` (ids `miso:<panel>:<name>`, `tool: 'markets'`). It registers no view,
tool or key of its own.

| Section | Panel | Op | What it shows |
|---|---|---|---|
| `miso:prices:components` | Prices | `markets.list` | LMP = MEC + MLC + MCC: which column is published and its sign |
| `miso:prices:elmp-effect` | Prices | `miso.elmp-effect` | ex-post minus ex-ante by hour (every hour ELMP moved MEC or any node's price), flagged hours, the op's notes and inferred inputs |
| `miso:constraints:rdt` | Constraints | `miso.rdt` | RDT shadow prices by direction, penalty flags, each side's price, and the inputs it infers (`provenance.inferred`) |
| `miso:reserves:cascade` | Reserves | `markets.params` | the cascade, and the 2025-09-30 shortage parameters on the day |
| `miso:scoreboard:rungs` | Scoreboard | `markets.backcast --stored` | E0, E1, E2 by rung: the verdict (pass, fail, or not checked for a null `ok`), each rung's reasons and notes |

**The invented-data mark.** Every section that runs an op shows that result's `synthetic` warning, its `issues` and its
`market_notes` above its own content (`Marks` in `sections.tsx`, as the view's panels do; an extension cannot import
the view's). `tests/test_ui_marks.py` holds it by rendering each section on MISO's own documents marked as invented
(chatlmp-markets' `testing.ui_marks`), and the cards' reasons, inferred inputs and notes with it.

`miso.*` ops that write nothing are served by `POST /api/miso/op/<name>` (`src/chatlmp_miso/api.py`); the generic ones
by the Markets route. `miso.import` (filing a person's own files) is a CLI and MCP command only.
An op's refusal is shown with its reason and fix; an expected one answers 200 (`chatlmp_markets.api.view_status`), so it
logs no browser console error. Every money figure is written with `money(v, d.currency)`, from the `currency` of the result
it belongs to: never `F.usd` or a literal `$/MWh`.

## Checking it

From the repository root (this package is `markets/miso`, chatlmp-markets' extension `markets/common/frontend-ext`):

```sh
npm --prefix frontend ci --offline
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/miso/frontend-ext npm --prefix frontend run typecheck
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/miso/frontend-ext npm --prefix frontend run test:ext
```

`pytest tests/test_panels.py` (in `markets/miso`) runs both when `frontend/node_modules` and
`markets/common/frontend-ext` are there, and checks the registrations either way.

No section has been opened in a browser yet: the typecheck, the extension self-test and `tests/test_ui_marks.py`
check them, and no end-to-end smoke step covers them.
