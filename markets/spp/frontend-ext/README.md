# SPP's sections of the Markets view (UI extension)

A UI extension of the Chat LMP core's frontend, listed **after** the shared market layer's extension in `CHATLMP_UI_EXT`:

```sh
CHATLMP_UI_EXT=markets/common/frontend-ext:markets/spp/frontend-ext scripts/dev   # from the repository root
```

### Views and tools

This extension registers **no view, no tool and no key**. Its content goes into the panels of the one Markets view
(`tests/test_ui_spp.py` holds this).

## Sections

Each section is a `registerPanelSection({ id: 'spp:<panel>:<name>', tool: 'markets', ... })`, shown after the generic panel
content while SPP is the market on screen.

| Section | Panel | Reads | Shows |
|---|---|---|---|
| `spp:prices:components` | Prices | `spp.areas`, `spp.dc-ties --catalogue` | the two areas with their MEC, the components with their signs, the West DC Ties |
| `spp:prices:terms` | Prices | `markets.params --prefix data.terms.` | that the package has no downloader (you download SPP's files yourself and `chatlmp spp import --files` copies them in), and SPP's terms as dated, cited rows |
| `spp:constraints:flags` | Constraints | `markets.constraints` | VRL-priced constraints, kept apart from redispatch costs, and the count of market-to-market rows the generic op marks |
| `spp:reserves:sets` | Reserves | `markets.list`, `spp.curves` | the requirement sets by area; the posted scarcity curves with the rule check |
| `spp:scoreboard:rungs` | Scoreboard | `markets.list`, `markets.backcast` | every rung's bar and last result: the op's `ok` for every rung (`verdict.ts`: passed, failed with its reason, or not checked), E0 and E1 on the day on screen (E2 and E3 read stored rows only) |

Every card shows SPP's citation ("Source: Southwest Power Pool (SPP), Integrated Marketplace portal (portal.spp.org)",
the line SPP's terms ask for), visible, never collapsed. Every section shows, above what it read, that result's marks as
the view's own panels do: its `synthetic` warning
("Invented data"), the files' `issues`, the market's notes and, for SPP's own `spp.*` ops, their `notes` (where SPP puts what
the files said); the scoreboard shows its four rungs' marks once. `tests/test_ui_spp.py` runs the shared marks check
(`chatlmp_markets.testing.ui_marks`) on all five with this package's own documents. The Prices section gives the number of
intervals beside the MEC statistics, so one hour read is never taken for the day.

The view's market and day come from the URL it keeps (`?market=&mday=`). A relative import of the shared layer's
`state.ts` would tie this extension to where that package sits, and the two ship as separate packages.

Money is written from the `currency` of the result it belongs to (`spp.areas`, `spp.curves`, `markets.constraints`), never
with a literal dollar sign. `spp.curves` takes `interval` as a string.

## Checking it

**None of these sections has been opened in a browser yet**: what is checked is the typecheck, the extension self-test and
the rendered text of each section on a minimal DOM, not the layout a person sees. `tests/test_ui_spp.py` runs the core's typecheck and extension self-test on this repository's `frontend/` (with
`node_modules` installed: `npm --prefix frontend ci`) with this extension alone and after the shared layer's, when
`CHATLMP_SPP_UI_CHECKS=1`. Skipped, with the reason, otherwise.
