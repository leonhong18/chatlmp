"""The markets' smoke extension (the core's docs/testing.md, "Smoke segments"): the Markets view and a market's
reconstructed case, driven in a browser beside the core's steps.

    CHATLMP_E2E_EXT=$PWD/markets/common/e2e uv run python tests/e2e/smoke.py             # the core's steps, then these
    CHATLMP_E2E_EXT=$PWD/markets/common/e2e uv run python tests/e2e/smoke.py --markets   # these alone

Run it against servers started with the market packages installed and the markets' UI extensions loaded
(`CHATLMP_UI_EXT`: markets/common/frontend-ext first, then each market's frontend-ext), on a sandbox made in that
environment. Each step has a gate, so where its view or case is absent it is skipped (listed in `smoke.json`'s
`skipped`), never failed:

- `markets_view`: the Markets view (key 6) opens, lists exactly the markets `markets list` names, and every panel of
  every market shows its content or its refusal (a market with no files answers "unavailable"), never an error state
  and never a spinner left running; a full run also opens it in all six theme × mode combinations.
- `market_case`: the first built market case (`CASES`, `pjm-osm` first): the case notice bar shows the provider's
  notice whole ("Approximate public reconstruction …", "… not endorsed …"), the map draws the case's lines with the
  OpenStreetMap credit in its attribution control, and DC from the Solve tool gives a solved result.

Both also add the Markets view to the core's top-bar layout check (`Registry.viewport`).
"""
from __future__ import annotations

from smoke import ALL, READY, URL, PlaywrightTimeout, Registry, Smoke, case_built

NAME = "markets"
VIEW = "markets"  # the view's id (frontend-ext/markets.tsx, registerPage)
PANELS = ("prices", "constraints", "losses", "reserves", "scoreboard")  # frontend-ext/state.ts PANELS
CASES = ("pjm-osm", "miso-osm", "nyiso-osm", "spp-osm", "caiso-osm", "ieso-osm")  # the case step opens the first built
NOTICE = ("Approximate public reconstruction", "not endorsed")  # what every market asset's notice says

# what `markets list` names, asked the way the view asks (POST /api/markets/op/<name>)
LIST = """async () => { const r = await fetch('/api/markets/op/markets.list', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: '{}' })
  let d = null; try { d = await r.json() } catch {}
  return { status: r.status, ids: (d?.markets ?? []).map((m) => m.id), error: d?.error?.message ?? null } }"""
# the market ids the view's switcher offers (a segmented control up to seven markets, a select beyond)
SWITCHER = """() => { const p = document.querySelector('.page.markets')
  const seg = p.querySelectorAll(".page-ctl [aria-label='Market'] [role=radio]")
  if (seg.length) return [...seg].map((b) => b.dataset.id)
  const sel = p.querySelector("select[aria-label='Market']")
  return sel ? [...sel.options].map((o) => o.value) : [] }"""
SETTLED = "() => { const p = document.querySelector('.page.markets'); return !!p && !p.querySelector('.loading') }"
# what the open panel shows: its content (tiles, cards), its refusal (.mk-missing), an error state, a spinner
PANEL = """() => { const p = document.querySelector('.page.markets'), tab = p.querySelector('nav.mk-tabs [role=radio][aria-checked=true]')
  return { market: p.querySelector(".page-ctl [aria-label='Market'] [aria-checked=true]")?.dataset.id
             ?? p.querySelector("select[aria-label='Market']")?.value ?? null,
    panel: tab?.dataset.id ?? null, tab: tab?.textContent ?? null,
    tiles: p.querySelectorAll('.mk-tiles .tile').length, cards: p.querySelectorAll('.pcard').length,
    refusals: [...p.querySelectorAll('.mk-missing')].map((e) => e.querySelector('b')?.textContent ?? ''),
    errors: [...p.querySelectorAll('.error-state')].map((e) => [e.querySelector('b')?.textContent, e.querySelector('.error-msg')?.textContent].filter(Boolean).join(': ')),
    empty: p.querySelectorAll('.empty-state').length, loading: p.querySelectorAll('.loading').length,
    sections: p.querySelectorAll('.mk-sections > *').length, invented: !!p.querySelector('.mk-banner') } }"""
NOTICE_BAR = """() => { const n = document.querySelector('.case-notice'); if (!n) return null
  const r = n.getBoundingClientRect(), cs = getComputedStyle(n)
  return { text: n.textContent.trim(), visible: r.width > 0 && r.height > 0 && cs.visibility !== 'hidden',
    clipped: n.scrollHeight > n.clientHeight + 1 || n.scrollWidth > n.clientWidth + 1, ellipsis: cs.textOverflow === 'ellipsis' } }"""
CREDIT = """() => { const a = document.querySelector('.maplibregl-ctrl-attrib'); if (!a) return null
  const inner = a.querySelector('.maplibregl-ctrl-attrib-inner'), r = inner?.getBoundingClientRect()
  return { text: inner?.textContent ?? '', visible: !!r && r.width > 0 && r.height > 0,
    link: !!inner?.querySelector('a[href*="openstreetmap.org"]') } }"""
DRAWN = """() => { const m = window.__gridMap
  return m.loaded() && !m.isMoving() && m.queryRenderedFeatures(undefined, { layers: ['branch-hit'] }).length > 0 }"""
SOLVE_STATUS = """() => ({ head: document.querySelector('.panel .status b')?.textContent ?? null,
  ok: !!document.querySelector('.panel .status.ok'), detail: document.querySelector('.panel .status span')?.textContent ?? null,
  method: document.querySelector("[aria-label='Solution method'] [aria-checked=true]")?.dataset.id ?? null,
  stats: Object.fromEntries([...document.querySelectorAll('.panel .stats .stat')].map((e) =>
    [e.querySelector('.stat-l')?.textContent, e.querySelector('.stat-v')?.textContent])) })"""


# ---- the Markets view --------------------------------------------------------------------------------------------------
def _view_gate(s: Smoke) -> str | None:
    return None if s.has_view(VIEW) else "the UI has no Markets view (CHATLMP_UI_EXT names no markets/common/frontend-ext)"


def _settle(s: Smoke) -> bool:
    """Wait until the open panel (and the sections a market package adds) has stopped loading: twice, half a second
    apart, as a section may start its own request once the panel's answer is in."""
    for _ in range(2):
        try:
            s.page.wait_for_function(SETTLED, timeout=120000)
        except PlaywrightTimeout:
            return False
        s.page.wait_for_timeout(500)
    return bool(s.page.evaluate(SETTLED))


def _shown(x: dict) -> bool:
    """A panel shows its content or its refusal, and no error state and no spinner."""
    return x is not None and not x["errors"] and not x["loading"] and bool(x["tiles"] or x["cards"] or x["refusals"])


def _open_view(s: Smoke, theme: str, mode: str, extra: str = "") -> None:
    case = "&case=texas2k" if case_built(s, "texas2k") else ""  # a page needs no case; Texas2k is quick to open
    s.page.goto(f"{URL}/?view={VIEW}{case}&theme={theme}&mode={mode}{extra}")
    s.page.wait_for_selector(".page.markets, main .page .error-state, main .page .empty-state", timeout=120000)


def _choose(s: Smoke, market: str | None = None, panel: str | None = None) -> None:
    page = s.page
    if market is not None:
        if page.locator("select[aria-label='Market']").count():
            page.select_option("select[aria-label='Market']", market)
        else:
            page.click(f".page.markets .page-ctl [aria-label='Market'] [data-id='{market}']")
    if panel is not None:
        page.click(f".page.markets nav.mk-tabs [role=radio][data-id='{panel}']")
    page.wait_for_timeout(150)


def markets_view(s: Smoke, quick: bool) -> None:
    page = s.page
    themes = ALL[:1] if quick else ALL
    theme, mode = themes[0]
    _open_view(s, theme, mode)
    out: dict = {"api": None, "ui": [], "list_error": None, "panels": {}, "themes": {}}
    s.checks["markets_view"] = out
    out["api"] = page.evaluate(LIST)
    if out["api"]["error"]:
        s.errors.append(f"markets list refused: {out['api']['error']}")
    if not page.locator(".page.markets").count():  # the view's own error or "no market is loaded"
        out["list_error"] = page.evaluate("() => document.querySelector('main .page')?.textContent?.slice(0, 300)")
        s.errors.append(f"the Markets view shows no market: {out['list_error']}")
        s.shot(f"{theme}-{mode}-markets")
        return
    out["ui"] = page.evaluate(SWITCHER)
    if out["ui"] != out["api"]["ids"]:
        s.errors.append(f"the Markets view lists {out['ui']}; markets list names {out['api']['ids']}")
    for market in out["ui"]:
        _choose(s, market=market)
        for panel in PANELS:
            _choose(s, panel=panel)
            settled = _settle(s)
            got = page.evaluate(PANEL)
            got["settled"] = settled
            out["panels"][f"{market}:{panel}"] = got
            if got["market"] != market or got["panel"] != panel or not _shown(got):
                s.errors.append(f"Markets view, {market} {panel}: neither its content nor its refusal: {got}")
            s.shot(f"{theme}-{mode}-markets-{market}-{panel}")
    # each theme × mode: the first market's Prices panel
    first = out["ui"][0] if out["ui"] else None
    for theme, mode in themes:
        _open_view(s, theme, mode, f"&market={first}&mpanel=prices" if first else "")
        settled = _settle(s)
        got = page.evaluate(PANEL) if page.locator(".page.markets").count() else None
        if got is not None:
            got["settled"] = settled
        out["themes"][f"{theme}-{mode}"] = got
        if not (got and _shown(got)):
            s.errors.append(f"Markets view in {theme} {mode}: the Prices panel shows neither its content nor its refusal: {got}")
        s.shot(f"{theme}-{mode}-markets")


def _check_view(c: dict, check) -> None:
    v = c["markets_view"]
    check(lambda: len(v["api"]["ids"]) > 0 and v["ui"] == v["api"]["ids"], "markets_view lists the markets",
          lambda: f"markets_view lists {v['ui']}; markets list names {v['api']['ids']} ({v['api']['error']})")
    check(lambda: len(v["panels"]) == len(v["ui"]) * len(PANELS), "markets_view did not open every market's panels")
    check(lambda: all(_shown(x) for x in v["panels"].values()), "markets_view panels",
          lambda: "markets_view panels with neither content nor refusal: "
                  + str({k: x for k, x in v["panels"].items() if not _shown(x)}))
    check(lambda: len(v["themes"]) == len(ALL) and all(x and _shown(x) for x in v["themes"].values()),
          "markets_view not shown in every theme × mode")


# ---- a market's reconstructed case -------------------------------------------------------------------------------------
def _market_case(s: Smoke) -> dict | None:
    built = {c["id"]: c for c in s.page.request.get(f"{URL}/api/cases").json()["cases"] if c["available"]}
    return next((built[c] for c in CASES if c in built), None)


def _case_gate(s: Smoke) -> str | None:
    if not s.has_tool("solve"):
        return "the UI has no solve tool"
    return None if _market_case(s) else f"no market case is built (none of {', '.join(CASES)})"


def market_case(s: Smoke, quick: bool) -> None:
    page = s.page
    case = _market_case(s)
    out: dict = {"case": case["id"], "api_notice": case.get("notice")}
    s.checks["market_case"] = out
    page.goto(f"{URL}/?case={case['id']}&theme=thermal&mode=dark&tool=solve&solve=dc")
    page.wait_for_selector(READY, timeout=240000)  # a first open builds the case's network
    page.wait_for_function("() => window.__gridMap && window.__gridMap.isStyleLoaded() && window.__gridMap.getSource('branches')",
                           timeout=60000)
    s.idle(1500)
    out["overlay"] = page.evaluate("() => !!document.querySelector('.welcome, .case-status')")
    out["case_meta"] = page.evaluate("() => document.querySelector('.case-meta')?.textContent ?? null")
    # the map draws the case: its lines in view (the whole case, as the 0 key fits it, if the first view shows none)
    try:
        page.wait_for_function(DRAWN, timeout=30000)
    except PlaywrightTimeout:
        s.key("0")
        try:
            page.wait_for_function(DRAWN, timeout=30000)
        except PlaywrightTimeout:
            pass
    out["drawn"] = page.evaluate("""() => { const m = window.__gridMap
        return { lines: m.queryRenderedFeatures(undefined, { layers: ['branch-hit'] }).length,
                 source: m.querySourceFeatures('branches').length } }""")
    # the notice bar: the provider's notice, whole
    out["notice"] = page.evaluate(NOTICE_BAR)
    # the credit the case's data asks for, in the map's attribution control (opened if it starts collapsed)
    credit = page.evaluate(CREDIT)
    if credit is not None and not credit["visible"] and page.locator(".maplibregl-ctrl-attrib-button").count():
        page.click(".maplibregl-ctrl-attrib-button")
        page.wait_for_timeout(300)
        credit = page.evaluate(CREDIT)
        credit["opened"] = True
    out["credit"] = credit
    s.shot(f"thermal-dark-market-{case['id']}")
    # DC from the Solve tool
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/solve"), timeout=120000) as got:
        page.click(".panel-body button.btn.primary:has-text('Solve')")
    resp = got.value
    out["dc_request"] = {"status": resp.status, "mode": (resp.request.post_data_json or {}).get("mode")}
    s.idle(800)
    out["dc"] = page.evaluate(SOLVE_STATUS)
    out["summary"] = s.summary()
    s.shot(f"thermal-dark-market-{case['id']}-dc")
    for msg in _case_problems(out):
        s.errors.append(f"market case {case['id']}: {msg}")


def _case_problems(o: dict) -> list[str]:
    out = []
    n, a, credit = o.get("notice"), o.get("api_notice") or "", o.get("credit")
    if o.get("overlay"):
        out.append("an overlay covers the deep link")
    if not o.get("drawn", {}).get("lines"):
        out.append(f"the map draws none of the case's lines: {o.get('drawn')}")
    if not (n and n["visible"] and not n["clipped"] and not n["ellipsis"]):
        out.append(f"the notice bar is missing or cut: {n}")
    elif not (n["text"] == a.strip() and all(w in n["text"] for w in NOTICE)):
        out.append(f"the notice bar reads {n['text']!r}; the case's notice is {a!r}")
    if not (credit and credit["visible"] and "OpenStreetMap" in credit["text"]):
        out.append(f"no OpenStreetMap credit shown: {credit}")
    dc = o.get("dc") or {}
    if not (o.get("dc_request", {}).get("status") == 200 and o["dc_request"].get("mode") == "dc"
            and dc.get("ok") and dc.get("head") == "Solved" and dc.get("method") == "dc" and o.get("summary")):
        out.append(f"DC from the Solve tool did not give a solved result: {o.get('dc_request')} {dc} {o.get('summary')}")
    return out


def _check_case(c: dict, check) -> None:
    check(lambda: not _case_problems(c["market_case"]), "market_case",
          lambda: f"market_case: {_case_problems(c['market_case'])}")


def register(reg: Registry) -> None:
    reg.mode("markets")
    reg.segment("markets", 2)
    reg.step("markets_view", markets_view, segment="markets", order=460, modes=("markets", "pages"), gate=_view_gate,
             checks=_check_view)
    reg.step("market_case", market_case, segment="markets", order=470, modes=("markets",), gate=_case_gate,
             checks=_check_case)
    reg.viewport(110, view=VIEW)  # the core's top-bar layout check, where the UI registered the view
