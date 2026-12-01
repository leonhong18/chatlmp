# PJM's sections of the Markets view

A UI extension of the Chat LMP core's frontend (`docs/extending.md`, "UI extensions"), listed after `chatlmp-markets`'
own extension. From the repository root:

```sh
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/pjm/frontend-ext scripts/dev
```

It adds sections to the generic panels of the Markets view and registers no view, tool or key of its own.
Each section reads the op an agent reads: `markets.*` through `/api/markets/op/<name>`, `pjm.*` through `/api/pjm/op/<name>`
(`src/chatlmp_pjm/api.py`), so a refusal reaches the page with its reason and fix. An expected refusal answers 200 with the
error document, so `call` reads `error` from the body and never relies on the status. Money is labelled from the `currency`
of the result it belongs to and never converted: use `money(v, currency)`, not `F.usd` or a literal `$`. Every section
that reads an op shows that result's invented-data mark (`synthetic`), its issues and its market notes above its own
content (`Marks`, a copy of the view's rule, since one extension cannot import another's): a new section answers
through `Answered`, or renders `<Marks doc={...} />` for each result it reads.

| Section id | Panel | Reads | Shows |
|---|---|---|---|
| `pjm:prices:components` | Prices | `markets.list`, `markets.decompose` | PJM's components: sign, the column of each price file, the day's range |
| `pjm:constraints:penalties` | Constraints | `markets.constraints` | constraints with penalty-priced flags, the dispatch and pricing penalties |
| `pjm:constraints:contingencies` | Constraints | `pjm.contingency-graph` | the saved list's stations and edges |
| `pjm:reserves:requirement-sets` | Reserves | `pjm.reserves` | clearing by requirement set and product, MW short of the requirement, the cascade check |
| `pjm:scoreboard:rungs` | Scoreboard | `markets.backcast --stored` | each rung's verdict and report-only bars |

The market and day come from the page's URL (`market`, `mday`), which the Markets view keeps current: the view's
`state.ts` cannot be imported from a separate package, because the core gives one extension no alias for another.

## Checking it

`tests/test_ui_pjm.py` runs the core's typecheck and extension self-test on the repository's own `frontend/`, with
chatlmp-markets' extension (`markets/common/frontend-ext`) listed first, and checks that the extension registers no view,
tool or key; `tests/test_ui_marks.py` renders each section without a browser through chatlmp-markets' marks check
(`chatlmp_markets.testing.ui_marks`, its `frontend-ext/kit/marks.mjs`) on this package's own op documents, marked
invented, and fails on a section that does not show the mark. Both skip with the reason until the frontend's
dependencies are installed. From the repository root:

```sh
npm --prefix frontend ci
CHATLMP_UI_EXT=$PWD/markets/common/frontend-ext:$PWD/markets/pjm/frontend-ext npm --prefix frontend run typecheck
```
