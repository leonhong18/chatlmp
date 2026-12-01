# CAISO's sections of the Markets view

A UI extension of the Chat LMP core (the core's `docs/extending.md`, "UI extensions"). It adds CAISO's sections to the
Markets view that `chatlmp-markets` owns, through the core's `registerPanelSection`, so it has **no view, tool or key of its
own**. **Not checked in a browser:** the sections are typechecked and rendered without a browser by the tests below, but
no one has opened them in a browser yet, and no browser smoke step covers them. Every card that shows OASIS figures
carries the credit "Source: California ISO (OASIS)" visibly. List it after chatlmp-markets' extension, from the
repository root:

```sh
CHATLMP_UI_EXT=markets/common/frontend-ext:markets/caiso/frontend-ext scripts/dev
```

| Section | Panel | Reads |
|---|---|---|
| `caiso:prices:components` | Prices | `markets.decompose`, `caiso.footprint`: energy, congestion, loss and GHG by BAA, each BAA's role |
| `caiso:constraints:penalty` | Constraints | `markets.constraints`: penalty-priced flags, by constraint and cause |
| `caiso:reserves:ir` | Reserves | `caiso.ir`, `caiso.ghg`: IR and RC per EDAM BAA and product; the GHG component per BAA |
| `caiso:scoreboard:rungs` | Scoreboard | `markets.list`, `markets.backcast`: E0, E1 and E2 with their bars (E2 stored only) |
| `caiso:prices:files` | Prices | `caiso.files`: your files folder, the OASIS products in it, CAISO's terms and the credit line |

The sections read the same ops agents run (`POST /api/markets/op/<name>` and `POST /api/caiso/op/<name>`), so a refusal
reaches the page with its reason and fix. Every money figure is labelled from its result's `currency`. They take the view's
day from the page URL (`?mday=`), because the core gives a later extension no import path to an earlier one's `state.ts`.
The all-node reads (IR, RC and GHG) and E0 and E1 scoring run when you press their button, not on opening the panel.

**No fetching.** The package contacts neither OASIS nor any CAISO API. The files section shows what `chatlmp caiso import`
copied into your folder and says "Source: California ISO (OASIS)": CAISO's terms require crediting the California ISO
wherever its content is shown.

**Invented data.** Every result a section reads shows its own `synthetic` warning above its content (`Mark`) and its
flags, reasons, issues, notes and the market's notes under it (`Findings`): the view's banner sits above the panel, but an
extension cannot import the view's `Marks`, so these sections render their results' marks themselves. A scoreboard rung
reads pass, fail or "not checked" (`ok` true, false or null).

## Checking it

From the repository root, with the core's frontend dependencies installed (`npm --prefix frontend ci`):

```sh
CHATLMP_UI_EXT=markets/common/frontend-ext:markets/caiso/frontend-ext npm --prefix frontend run typecheck
CHATLMP_UI_EXT=markets/common/frontend-ext:markets/caiso/frontend-ext npm --prefix frontend run test:ext
```

`tests/test_frontend_ext.py` checks the section ids always and runs those two checks when `frontend/node_modules` and
chatlmp-markets' extension (`markets/common/frontend-ext`) are present; otherwise it skips with the reason.
`tests/test_ui_marks.py` runs the shared marks check (`chatlmp_markets.testing.ui_marks`, which renders without a
browser) on these sections with this package's own op documents from the marked synthetic files folder, the
read-when-asked ones from a copy whose switches start on, and fails on any section that read a result and does not show
its mark.
