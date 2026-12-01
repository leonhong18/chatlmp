"""Headless-browser smoke test: drive every tool and page in all six theme × mode combinations; save screenshots.

    uv run python tests/e2e/smoke.py                  # servers must be running (scripts/dev) on a sandbox (sandbox.py)
    uv run python tests/e2e/smoke.py --quick          # one theme, all tools
    uv run python tests/e2e/smoke.py --pages          # only the first segment: the shell, the Runs page, the interface
                                                      # and race checks, and an extension's pages
    uv run python tests/e2e/smoke.py --imports        # only "Open case…" (uploads the Texas2k AUX, then deletes it)
    uv run python tests/e2e/smoke.py --timeseries     # only Time series: the Inputs row, and an extension's runs
    uv run python tests/e2e/smoke.py --runs           # only the shell, the Runs page and the interface checks (U1-U5)
    uv run python tests/e2e/smoke.py --races          # only late and out-of-order replies, a lost session, panel, dialog and key checks
    uv run python tests/e2e/smoke.py --build          # only the Build tool (adds, connects, removes, then undoes), dark and light
    uv run pytest -m e2e                              # same, as a test (skips if servers are down)
    uv run python tests/e2e/smoke.py --refresh-docs   # also overwrite docs/screenshots/ (or CHATLMP_SMOKE_REFRESH_DOCS=1)
    tests/e2e/run_sharded.sh 3                        # the full run split 3 ways, each shard its own browsers
                                                       # AND its own dev server; merges smoke.json and screenshots
    uv run python tests/e2e/smoke.py --plan 3         # which segments each of 3 shards runs (--workers T: their pools)
    CHATLMP_E2E_EXT=/path/to/ext uv run python tests/e2e/smoke.py  # with a smoke extension's steps too (see below)

The run is a registry of steps in segments (`register_core`, "the segment registry" below): each step has its place
in the run, the single-run flags that select it, a data gate (a step whose case, data or UI is absent here is skipped
and listed in `smoke.json`'s `skipped`, never failed) and its own value checks (`check_full`); each segment, the unit a
shard runs on one fresh browser, has a weight and the worker pool it needs. A plug-in package brings its own steps
through `CHATLMP_E2E_EXT` (docs/testing.md "Smoke segments"): directories, in order, each holding a `smoke_ext.py`
whose `register(registry)` adds segments, steps (also into a core segment), single-run flags of its own
(`Registry.mode`), viewport rows and welcome sections. Unset or empty, it names none: the core's steps alone. A name
two owners register stops the run, naming both.

Screenshots go to the git-ignored .smoke-output/ as PNG, beside `smoke.json`: `<theme>-<mode>-<tool>.png` for a
tool or page in one theme × mode (`thermal-dark-welcome.png`, `transit-light-opf.png`), plus `overview-<theme>-<mode>.png`
and `ieee118-thermal-dark.png` from the overviews. `--refresh-docs` or `CHATLMP_SMOKE_REFRESH_DOCS=1` writes them (and
`smoke.json`) to docs/screenshots/ instead, each converted to WebP under the same name, where README.md and docs/
reference the ones worth keeping (tests/test_docs_images.py checks every reference resolves and flags anything left
over). The run also checks the acceptance
items that need a browser: Texas2k draws geographically, AC converges, a 345 kV outage re-solves in
under a second, the PTDF heat map, the FCITC limiter table, the hosting heatmap and its site click-through, the N-1
click-through and the OPF LMPs render, an edit pushes each map feature once and leaves an unused contour alone,
parallel circuits never overlap, replies held back on the network never land on the wrong case, a session the server
closed is offered back with its edits, there are no page errors, and nothing is requested outside 127.0.0.1.
The shell checks run first: the welcome view on a first visit (and never over a deep link) over the case the API
marks `default`, if any, and with none nothing opening on its own, the keyboard map and the command palette. The Runs page lists an agent's sweep, tune and snapshot (run as `e2e-…` on the server's own
data, and removed afterwards), filters them and opens one on the map, shows a failed poll and recovers, and has an empty
state; every tool panel has a status chip and, with nothing to show yet, a one-line empty state with its next action; the
Runs page, the panels and the top bar keep their text at 4.5:1 (WCAG AA) in each theme they run in; the top bar fits at
1280×800 and 1440×900; a registered inspector section renders; a line derated and a unit derated and tripped from
the inspector land in the edit list, which copies the API's CLI command, removes one and puts it back (dark and light);
the Build tool adds a substation, a line to it, a load and a unit, removes a branch, a unit and a bus, says the island
it made, copies the API's CLI command and undoes back to the case's exact state (dark and light). Every console message is recorded in
smoke.json, and any error or warning from the app fails the run (Chrome's own SwiftShader GL notices are counted apart). The import flow uploads Texas2k's PowerWorld AUX through "Open case…", checks the
import report, solves the imported case and runs its Contingency and OPF panels, then deletes the upload.

`run_sharded(k, n)` (`--shard k/n`) runs the same segments as the single-process `run(quick=False)`, just split
across `n` processes each on its own browser(s): identical check keys and assertions, no new coverage and none
removed. `tests/e2e/run_sharded.sh` is the normal entry point: it gives every shard its own dev server (own
ports, own writable data dirs, own `CHATLMP_WORKERS` - sized from the segments' declared pools by `--plan n
--workers T`) rather than pointing every shard at one shared server, since that let shards' jobs queue
behind each other on one worker pool and race on shared mutable server state. Calling `smoke.py --shard`/
`--merge` directly is for debugging one shard against a server you started yourself.

`GS_E2E_WAIT_SCALE` (default 1) multiplies every wait_for_selector/wait_for_function timeout and every
wait_for_timeout duration (`_scale_waits`), so a gate run on a busy machine can ask for 2x or 3x patience
without editing every call site. It never touches a measured latency (`outage`/`outage_pypsa`'s
`round_trip_ms`, timed with `time.perf_counter()`): those stay real numbers, each carrying the 1-minute load
average at the moment it was measured (`load_1m`), so slowness is visible instead of hidden behind a looser
guard.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from sandbox import Guard

from chatlmp.config import DATA

ROOT = Path(__file__).resolve().parents[2]
REFRESH_DOCS = os.environ.get("CHATLMP_SMOKE_REFRESH_DOCS") == "1" or "--refresh-docs" in sys.argv
OUT = (ROOT / "docs" / "screenshots") if REFRESH_DOCS else (ROOT / ".smoke-output")
URL = os.environ.get("CHATLMP_UI_URL", "http://127.0.0.1:5180")
ALL = [("thermal", "dark"), ("thermal", "light"), ("livewire", "dark"), ("livewire", "light"), ("transit", "light"), ("transit", "dark")]
TOOL_THEMES = ALL  # every tool in all six theme × mode combinations
# a top-bar readout on screen: one the bar has no room for is hidden (.ro-cut), and a wait needs a visible one
READY = ".summary .ro:not(.ro-cut)"


# Chrome's GPU process reports SwiftShader's own performance notices as console warnings ("GPU stall due to
# ReadPixels" when a screenshot reads the WebGL canvas back): they come from the headless browser, not from the app.
GPU_NOTICE = ("GL Driver Message", "GPU stall due to ReadPixels")
_SID_RE = re.compile(r"/api/sessions/([^/]+)/")
WAIT_SCALE = float(os.environ.get("GS_E2E_WAIT_SCALE", "1") or "1")  # a gate on a busy machine can ask for more
# patience (2x, 3x) without editing every call site - see _scale_waits(). Never scales a measured latency
# (round_trip_ms etc.): only how long the harness waits for the UI to respond before calling that a failure.


def _scale_waits(page: Page) -> None:
    """Multiply every `wait_for_selector`/`wait_for_function` timeout and every `wait_for_timeout` duration on
    `page` by WAIT_SCALE, and scale the page's own default action timeout (covers `click`, `screenshot` and
    anything else that falls back to it) the same way. A no-op at the default WAIT_SCALE == 1."""
    page.set_default_timeout(30000 * WAIT_SCALE)
    if WAIT_SCALE == 1:
        return
    orig_selector, orig_function, orig_timeout = page.wait_for_selector, page.wait_for_function, page.wait_for_timeout

    def wait_for_selector(selector, *, timeout=None, **kw):
        return orig_selector(selector, timeout=timeout * WAIT_SCALE if timeout is not None else None, **kw)

    def wait_for_function(expression, *, arg=None, timeout=None, **kw):
        return orig_function(expression, arg=arg, timeout=timeout * WAIT_SCALE if timeout is not None else None, **kw)

    def wait_for_timeout(timeout):
        return orig_timeout(timeout * WAIT_SCALE)

    page.wait_for_selector = wait_for_selector
    page.wait_for_function = wait_for_function
    page.wait_for_timeout = wait_for_timeout


# what the UI registered: the app's own registry modules, as the dev server serves them (the same instances it uses)
REGISTERED = """async () => {
  const t = await import('/src/tools/registry.ts'), p = await import('/src/pages/registry.ts')
  return { tools: Object.fromEntries(t.everyTool().map((x) => [x.id, x.key])), views: Object.fromEntries(p.allPages().map((x) => [x.id, x.key])),
    view_titles: Object.fromEntries(p.allPages().map((x) => [x.id, { title: x.title, key: x.key }])),
    extensions: window.__chatlmpExtensions ?? [] } }"""
# the tools the open case offers (its rail), in order, read from the app's own registry
RAIL = """async () => (await import('/src/tools/registry.ts')).allTools().map((t) => ({ id: t.id, title: t.title, key: t.key }))"""


class Smoke:
    def __init__(self, page: Page):
        _scale_waits(page)
        self.page = page
        self.errors: list[str] = []
        self.external: list[str] = []
        self.checks: dict[str, object] = {}
        self.console: list[dict] = []  # every console message (U3: no error or warning from the app)
        self.gpu_notices = 0
        self.provoking: list[str] = []  # what a check makes fail on purpose (a mocked 503): its console line is expected
        self.provoked: list[str] = []
        self.bad_responses: list[str] = []  # every 127.0.0.1 response with status >= 400, "<status> <url>":
        # diagnostic only (never added to errors), so a 404 is never anonymous again
        self.sid: str | None = None  # this page's own session, from its own traffic (POST /api/sessions'
        # response body, in _resp - never GET /api/sessions' server-wide "newest-used" list, which is some
        # other shard's session once more than one page is open)
        self._registered: dict | None = None
        page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        page.on("console", self._console)
        page.on("request", lambda r: self._req(r.url))
        page.on("response", lambda r: self._resp(r))

    def _console(self, m) -> None:
        if m.type not in ("error", "warning"):
            return
        if m.type == "warning" and any(g in m.text for g in GPU_NOTICE):
            self.gpu_notices += 1
            return
        if any(p in m.text for p in self.provoking):
            self.provoked.append(m.text[:200])
            return
        self.console.append({"type": m.type, "text": m.text[:400], "url": self.page.url})
        self.errors.append(f"console.{m.type}: {m.text}")

    def _req(self, url: str) -> None:
        m = _SID_RE.search(url)
        if m:
            self.sid = m.group(1)
        if not (url.startswith("http://127.0.0.1") or url.startswith("ws://127.0.0.1") or url.startswith("data:") or url.startswith("blob:")):
            self.external.append(url)

    def _resp(self, resp) -> None:
        if resp.status >= 400:
            self.bad_responses.append(f"{resp.status} {resp.url}")
        # A plain Solve round trip never makes a later request whose URL names the session (only
        # network/outage/etc. edits do), so _SID_RE alone can leave self.sid at None through the whole Outage
        # block. The id is in the body of this page's own POST /api/sessions, which always fires - read it there.
        if resp.request.method == "POST" and resp.url.rstrip("/").endswith("/api/sessions"):
            try:
                self.sid = resp.json()["network"]["session"]
            except Exception:
                pass

    def open(self, theme: str, mode: str, tool: str = "solve", case: str = "texas2k", solve: str = "ac") -> None:
        self.page.goto(f"{URL}/?case={case}&theme={theme}&mode={mode}&tool={tool}&solve={solve}")
        self.page.wait_for_selector(READY, timeout=30000)
        self.page.wait_for_function("() => window.__gridMap && window.__gridMap.isStyleLoaded() && window.__gridMap.getSource('branches')", timeout=30000)
        self.page.wait_for_timeout(1800)
        # a deep link goes straight to the studio: no welcome, no loading card left over
        if self.page.evaluate("() => !!document.querySelector('.welcome, .case-status')"):
            self.errors.append(f"overlay over a deep link: {case} {tool}")

    def registered(self) -> dict:
        """The views and tools the UI under test registered (the core's and its extensions', CHATLMP_UI_EXT: docs/
        extending.md "UI extensions") and the extensions it loaded, read from its own registries once a page is open."""
        if self._registered is None:
            if not self.page.url.startswith(URL):
                self.page.goto(f"{URL}/?view=runs")
            self.page.wait_for_function("() => window.__chatlmpExtensions !== undefined", timeout=30000)
            self._registered = self.page.evaluate(REGISTERED)
        return self._registered

    def has_tool(self, tool_id: str) -> bool:
        return tool_id in self.registered()["tools"]

    def has_view(self, view_id: str) -> bool:
        return view_id in self.registered()["views"]

    def rail(self) -> list[dict]:
        """The open case's tools, in rail order (id, title, key)."""
        return self.page.evaluate(RAIL)

    def idle(self, extra: int = 600) -> None:
        self.page.wait_for_function("() => !document.querySelector('.toast.busy, .case-status .loading')", timeout=120000)
        self.page.wait_for_timeout(extra)

    def contour_bands(self, timeout_ms: int = 30000) -> int:
        """The heatmap's polygons once the map has drawn them. `querySourceFeatures` reads only the tiles loaded for
        the current view, so a count taken while the camera still moves (the `0` key fits the whole case) or while the
        GeoJSON worker re-tiles the new data reads 0: wait until the map has settled with the source loaded and holding
        features. A heatmap that stays empty is counted as 0, which the caller reports."""
        try:
            self.page.wait_for_function("""() => { const m = window.__gridMap
                return !m.isMoving() && m.loaded() && m.isSourceLoaded('contour') && m.querySourceFeatures('contour').length > 0 }""",
                timeout=timeout_ms)
        except PlaywrightTimeout:
            pass
        return self.page.evaluate("() => window.__gridMap.querySourceFeatures('contour').length")

    def shot(self, name: str) -> None:
        OUT.mkdir(parents=True, exist_ok=True)
        self.page.mouse.move(2, 400)
        self.page.wait_for_timeout(250)
        png = OUT / f"{name}.png"
        self.page.screenshot(path=str(png))
        if REFRESH_DOCS:
            # the docs ship WebP (the screenshot diet): Playwright itself can only capture PNG/JPEG
            from PIL import Image
            Image.open(png).save(OUT / f"{name}.webp", "WEBP", quality=85, method=6)
            png.unlink()

    def key(self, k: str) -> None:
        self.page.keyboard.press(k)

    def n1(self, timeout_s: float = 300) -> dict:
        """Run N-1 with the panel's method (Full AC by default) and wait for the background job to finish."""
        t0 = time.perf_counter()
        self.page.click("button:has-text('Run N-1')")
        self.page.wait_for_selector(".ctg-job[data-state=done]", timeout=int(timeout_s * 1000))
        self.page.wait_for_timeout(400)
        return self.page.evaluate("""(s) => ({ seconds: s,
            stats: Object.fromEntries([...document.querySelectorAll('.stats .stat')].map(e =>
              [e.querySelector('.stat-l')?.textContent, e.querySelector('.stat-v')?.textContent])),
            items: document.querySelectorAll('.ctg').length,
            pending: [...document.querySelectorAll('.ctg .item-s')].filter(e => e.textContent.includes('pending')).length })""",
            round(time.perf_counter() - t0, 1))

    def summary(self) -> dict:
        return self.page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.summary .ro')].map(e =>
            [e.querySelector('.ro-l').textContent, e.querySelector('.ro-v').textContent]))""")

    def click_branch(self, kv: float = 345.0) -> dict:
        """Click the midpoint of the longest drawn branch at `kv` (Outage tool active) and time the round trip."""
        info = self.page.evaluate(
            """(kv) => {
              const m = window.__gridMap
              const feats = m.querySourceFeatures('branches')
              let best = null, bestLen = 0
              for (const f of feats) {
                if (f.geometry.type !== 'LineString') continue  // a routed line split at a tile edge
                const c = f.geometry.coordinates
                const a = m.project(c[0]), b = m.project(c[1])
                const len = Math.hypot(a.x - b.x, a.y - b.y)
                if (f.properties.cls === 4 && len > bestLen && f.properties.off === 0) { best = { k: f.properties.k, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; bestLen = len }
              }
              return best
            }""", kv)
        before = self.page.evaluate("() => document.querySelector('.summary').innerText")
        t0 = time.perf_counter()
        self.page.mouse.click(info["x"], info["y"])
        self.page.wait_for_function("(b) => document.querySelector('.summary').innerText !== b || document.querySelector('.status b')?.textContent?.startsWith('Open')", arg=before, timeout=10000)
        self.page.wait_for_function("() => !document.querySelector('.toast.busy')", timeout=10000)
        info["round_trip_ms"] = (time.perf_counter() - t0) * 1000
        info["load_1m"] = round(os.getloadavg()[0], 1)  # the actual measured latency is never scaled by
        # GS_E2E_WAIT_SCALE - this makes a slow number legible (load, not a hidden guard) instead of hidden
        info["label"] = self.page.evaluate("() => document.querySelector('.panel .status b')?.textContent")
        return info


def shell(s: Smoke) -> None:
    """First visit: the welcome view lists every case over the default case (the one the API marks `default`, if any),
    which its Start here leads with; Esc dismisses it for good. With no default nothing opens on its own
    (`welcome_without_default`).
    Then the keyboard map (every page and tool key, Esc closes it) and the command palette (it reopens the welcome
    view)."""
    page = s.page
    cases = page.request.get(f"{URL}/api/cases").json()["cases"]
    default = next((c for c in cases if c.get("default")), None)
    welcome_without_default(s)
    # with nothing dismissed yet, a deep link still opens straight into the studio
    s.open("thermal", "dark", "transfer")
    s.checks["deep_link_no_welcome"] = not page.evaluate("() => !!document.querySelector('.welcome')")
    page.goto(f"{URL}/?theme=thermal&mode=dark")
    page.wait_for_selector(".welcome .case-item", timeout=30000)
    if default:
        page.wait_for_selector(READY, timeout=60000)  # the default case may be a large one
    page.wait_for_timeout(1500)
    s.checks["welcome"] = page.evaluate("""() => ({
        cases: document.querySelectorAll('.welcome .case-item').length,
        disabled: document.querySelectorAll('.welcome .case-item:disabled').length,
        quick: [...document.querySelectorAll('.welcome .quick-btn b')].map(e => e.textContent),
        opened: new URL(location.href).searchParams.get('case') })""")
    if s.checks["welcome"]["cases"] != len(cases) or s.checks["welcome"]["disabled"] != sum(not c["available"] for c in cases):
        s.errors.append(f"welcome lists {s.checks['welcome']} for {len(cases)} cases")
    # the default case opened behind it, and Start here leads with it
    s.checks["welcome_default"] = {"default": default and default["id"], "opened": s.checks["welcome"]["opened"]}
    if s.checks["welcome"]["opened"] != (default and default["id"]):
        s.errors.append(f"a bare visit opened {s.checks['welcome']['opened']!r}; the default case is "
                        f"{default and default['id']!r}")
    if default and s.checks["welcome"]["quick"][:1] != [default["title"]]:
        s.errors.append(f"the welcome view's Start here leads with {s.checks['welcome']['quick'][:1]}, not the default "
                        f"case {default['title']!r}")
    s.shot("thermal-dark-welcome")
    s.key("Escape")
    page.wait_for_selector(".welcome", state="detached", timeout=3000)
    if default:
        page.goto(f"{URL}/?theme=thermal&mode=dark")  # the same bare URL (openCase has since added ?case=)
        page.wait_for_selector(READY, timeout=60000)
        page.wait_for_timeout(800)
        s.checks["welcome_remembered"] = not page.evaluate("() => !!document.querySelector('.welcome')")
        if not s.checks["welcome_remembered"]:
            s.errors.append("welcome shown again after it was dismissed")
    else:  # no case opens on its own, so the bare URL shows the welcome view again (its way in): open one by link
        s.open("thermal", "dark", "solve")
    s.key("?")
    page.wait_for_selector(".keymap", timeout=3000)
    keys = page.evaluate("() => [...document.querySelectorAll('.keymap dt .kbd')].map(e => e.textContent)")
    s.checks["keymap"] = {"groups": page.evaluate("() => document.querySelectorAll('.keymap-grid section').length"), "keys": len(keys)}
    reg = s.registered()  # every registered page's and tool's key (the core's and its extensions'), then the shell's
    want = sorted({k.upper() for k in [*reg["views"].values(), *reg["tools"].values()]}) + [
        "N", "/", "?", "Esc", "A", "D", "Enter", "F", "0", "K", "V", "[", "]", "Y", "M"]
    missing = [k for k in want if k not in keys]
    if len(keys) != len(set(keys)):
        s.errors.append(f"a key is listed twice in the keyboard map: {sorted(k for k in set(keys) if keys.count(k) > 1)}")
    if missing:
        s.errors.append(f"keyboard map is missing {missing}")
    s.shot("thermal-dark-keys")
    s.key("Escape")
    page.wait_for_selector(".keymap", state="detached", timeout=3000)
    s.key("/")
    page.wait_for_selector(".palette input", timeout=3000)
    page.keyboard.type("welc")
    page.wait_for_timeout(200)
    s.key("Enter")
    page.wait_for_selector(".welcome", timeout=3000)
    s.checks["palette_welcome"] = True
    s.key("Escape")
    handoff(s)


class Held:
    """Hold the replies to requests matching `pattern` (and `method`): each request reaches the server at once, its
    response waits until `release()`. With `first_only`, only the first match is held; the rest pass."""

    def __init__(self, page: Page, pattern: str, method: str = "POST", first_only: bool = True):
        self.page, self.pattern, self.method, self.first_only = page, pattern, method, first_only
        self.held: list = []
        self.seen = 0
        page.route(pattern, self._on)

    def _on(self, route) -> None:
        if route.request.method != self.method or (self.first_only and self.seen):
            route.continue_()
            return
        self.seen += 1
        self.held.append((route, route.fetch()))

    def wait(self, n: int = 1, timeout_ms: int = 30000) -> None:
        t0 = time.perf_counter()
        while len(self.held) < n:
            if (time.perf_counter() - t0) * 1000 > timeout_ms:
                raise TimeoutError(f"no request to {self.pattern} was held")
            self.page.wait_for_timeout(50)

    def release(self) -> None:
        # answer the held requests before the route goes: unrouting hands any still pending on to the network
        for route, resp in self.held:
            route.fulfill(response=resp)
        self.held.clear()
        self.page.unroute(self.pattern, self._on)


def reply_order(s: Smoke) -> None:
    """Replies that arrive late or out of order never land on the wrong case: a solve sent on IEEE 118 whose reply
    arrives after IEEE 300 has opened, and two quick case switches whose replies arrive in reverse (an extension adds
    its own cases' races as steps after this one)."""
    page = s.page
    pick = ".case-pick select"
    on = lambda case: page.wait_for_function("(c) => document.querySelector('.case-pick select')?.value === c", arg=case, timeout=60000)
    out: dict = {}
    # a solve's reply after a case switch
    s.open("thermal", "dark", "solve", case="ieee118", solve="dc")
    h = Held(page, "**/api/sessions/*/solve")
    s.key("a")
    h.wait()
    page.select_option(pick, "ieee300")
    on("ieee300")
    s.idle(800)
    before = s.summary()
    h.release()
    page.wait_for_timeout(1500)
    out["solve_after_switch"] = {"kept": s.summary() == before, "case": page.evaluate(f"() => document.querySelector('{pick}').value"),
                                 "summary": s.summary()}
    # two case switches, the first one's reply last
    h = Held(page, "**/api/sessions")
    page.select_option(pick, "ieee118")
    h.wait()
    page.select_option(pick, "texas2k")
    on("texas2k")
    s.idle(800)
    h.release()
    page.wait_for_timeout(2500)
    out["two_switches"] = page.evaluate(f"""() => ({{ case: document.querySelector('{pick}').value,
        url: new URLSearchParams(location.search).get('case') }})""")
    s.checks["reply_order"] = out
    if not (out["solve_after_switch"]["kept"] and out["solve_after_switch"]["case"] == "ieee300"):
        s.errors.append(f"reply order: a solve's late reply changed the next case: {out['solve_after_switch']}")
    if out["two_switches"] != {"case": "texas2k", "url": "texas2k"}:
        s.errors.append(f"reply order: an earlier case switch's late reply won: {out['two_switches']}")


def lost_session(s: Smoke) -> None:
    """A session the server closes (here, twelve newer ones push it out of the store) says so on its card, keeps the
    map, and Reopen brings the case back with its edit in the undo history."""
    page = s.page
    s.open("thermal", "dark", "outage", case="texas2k", solve="dc")
    s.click_branch()
    undo = "() => document.querySelector(\"button[aria-label='Undo']\")?.title"
    before = page.evaluate(undo)
    for _ in range(12):
        page.request.post(f"{URL}/api/sessions", data={"case": "ieee118"})
    out: dict = {"undo_before": before}
    try:
        page.wait_for_selector(".case-status .error-state:has-text('This session has ended')", timeout=15000)
        out["card"] = True
        page.click(".case-status button:has-text('Reopen with 1 edit')")
        page.wait_for_selector(".case-status", state="detached", timeout=60000)
        s.idle(500)
        out["undo_after"] = page.evaluate(undo)
    except Exception as e:  # noqa: BLE001 - recorded as a failed check
        out["error"] = str(e)[:300]
    s.checks["lost_session"] = out
    if not (out.get("card") and before and out.get("undo_after") == before):
        s.errors.append(f"a lost session was not offered back with its edit: {out}")


def _pct(text: str | None) -> str | None:
    """The leading percentage of a slider's readout ("40% of nameplate" and "40%" read the same)."""
    m = re.match(r"\s*([\d.,]+)%", text or "")
    return m.group(1) if m else None


def _settled(page: Page, js: str, tries: int = 20, interval_ms: int = 100):
    """Poll `js` until two consecutive reads agree (whatever it reads has stopped changing), or give up after
    `tries` and return the last read. A condition wait in place of a fixed delay before a one-shot read: it
    returns as soon as the DOM is stable instead of racing a fixed timeout, and still bounds the worst case
    (tries * interval_ms, scaled by GS_E2E_WAIT_SCALE same as any other wait on `page`)."""
    prev = page.evaluate(js)
    for _ in range(tries):
        page.wait_for_timeout(interval_ms)
        cur = page.evaluate(js)
        if cur == prev:
            return cur
        prev = cur
    return prev


def ui_checks(s: Smoke) -> None:
    """Panels and dialogs that must hold up: the OPF wind slider starts where the Solve panel's does; Transfer's Bus
    mode sticks on a multi-area case and its area list has a name; Open case… keeps Esc from closing it during an
    upload, offers Cancel, keeps Tab inside and gives focus back to its button; every Lab switch has a name; a hand-typed
    `?solve=AC` opens; a validation error reads as text; a segmented control moves with the arrow keys."""
    page = s.page
    out: dict = {}
    wind = "() => [...document.querySelectorAll('.panel .slider')].find(e => e.textContent.includes('Wind availability'))?.querySelector('.slider-l b')?.textContent"
    s.open("thermal", "dark", "solve", case="texas2k", solve="dc")
    solve_wind = _settled(page, wind)
    s.key("p")
    out["wind"] = {"solve": solve_wind, "opf": _settled(page, wind)}
    s.key("t")
    page.wait_for_timeout(400)
    page.click(".end-source .seg button:has-text('Bus')")
    page.wait_for_timeout(200)
    out["bus_mode"] = page.evaluate("() => document.querySelector(\".end-source .seg button[aria-checked='true']\")?.textContent")
    page.click(".end-source .seg button:has-text('Area')")
    page.wait_for_timeout(200)
    out["area_label"] = page.evaluate("() => document.querySelector('.end-source select')?.getAttribute('aria-label')")
    # a segmented control: arrow keys move the choice
    page.focus(".end-source .seg button[aria-checked='true']")
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(200)
    out["seg_arrow"] = page.evaluate("() => document.querySelector(\".end-source .seg button[aria-checked='true']\")?.textContent")
    page.click(".end-source .seg button:has-text('Area')")
    # Open case…: an upload held in flight
    held: list = []
    pattern = "**/api/uploads/*/files/*"
    page.route(pattern, lambda r: held.append(r))
    page.click("button[aria-label='Open case…']")
    page.wait_for_selector(".open-case .drop", timeout=5000)
    page.set_input_files(".open-case input[type=file]", files=[{"name": "e2e-hold.m", "mimeType": "text/plain",
                                                                "buffer": b"function mpc = e2e\n"}])
    page.click(".open-case button:has-text('Import')")
    t0 = time.perf_counter()
    while not held and time.perf_counter() - t0 < 10:
        page.wait_for_timeout(50)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    out["esc_while_sending"] = {"open": page.evaluate("() => !!document.querySelector('.open-case')"),
                                "focus_inside": page.evaluate("() => !!document.activeElement?.closest('.open-case')")}
    page.click(".open-case button:has-text('Cancel')")
    page.wait_for_selector(".open-case button:has-text('Import')", timeout=10000)
    for r in held:  # before unrouting, which would hand them on to the network
        r.abort()
    page.unroute(pattern)
    outside = 0
    for _ in range(40):
        page.keyboard.press("Tab")
        outside += page.evaluate("() => !document.activeElement?.closest('.open-case')")
    out["tab_outside"] = outside
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    out["focus_back"] = page.evaluate("() => document.activeElement?.getAttribute('aria-label')")
    s.key("l")
    page.wait_for_timeout(500)
    out["lab_unnamed"] = page.evaluate("() => [...document.querySelectorAll('.panel .switch')].filter(b => !b.getAttribute('aria-label')).length")
    # a hand-typed link and a validation error
    page.goto(f"{URL}/?case=ieee118&solve=AC&theme=thermal&mode=dark")
    page.wait_for_selector(READY, timeout=30000)
    s.idle(500)
    out["solve_AC"] = page.evaluate("() => !document.querySelector('.case-status .error-state')")
    s.provoking.append("status of 422")  # the bad solve below, on purpose
    out["detail"] = page.evaluate("""async () => {
      const { api } = await import('/src/api.ts')
      const sid = (await (await fetch('/api/sessions')).json()).sessions[0].id
      try { await api.solve(sid, 5) } catch (e) { return e.message }  // FastAPI's list-shaped 422
      return null }""")
    page.wait_for_timeout(300)  # its console line lands while it is still expected
    s.provoking.remove("status of 422")
    s.checks["ui_checks"] = out
    bad = [k for k, ok in (
        ("wind", bool(out["wind"]["solve"]) and _pct(out["wind"]["solve"]) == _pct(out["wind"]["opf"])),
        ("bus_mode", out["bus_mode"] == "Bus"), ("area_label", out["area_label"] == "Source area"),
        ("seg_arrow", out["seg_arrow"] == "Bus"),
        ("esc_while_sending", out["esc_while_sending"] == {"open": True, "focus_inside": True}),
        ("tab_outside", out["tab_outside"] == 0), ("focus_back", out["focus_back"] == "Open case…"),
        ("lab_unnamed", out["lab_unnamed"] == 0), ("solve_AC", out["solve_AC"]),
        ("detail", bool(out["detail"]) and "[object Object]" not in out["detail"] and "mode" in out["detail"])) if not ok]
    if bad:
        s.errors.append(f"ui checks failed: {', '.join(bad)}: {out}")


def handoff(s: Smoke) -> None:
    """An agent's snapshot (made here through the API: Texas2k with one 345 kV line open) opens from
    /?snapshot=<id> with that edit in the undo history."""
    page, api = s.page, s.page.request
    sess = api.post(f"{URL}/api/sessions", data={"case": "texas2k", "mode": "dc"}).json()
    br = sess["network"]["branches"]
    k = next(i for i, (kv, kind) in enumerate(zip(br["kv"], br["kind"])) if kv == 345 and kind == "l")
    sid = sess["network"]["session"]
    api.post(f"{URL}/api/sessions/{sid}/edit?solve=none", data={"op": "branch_status", "branch": k, "on": False})
    snap = api.post(f"{URL}/api/sessions/{sid}/snapshot", data={}).json()["snapshot"]
    page.goto(f"{URL}/?snapshot={snap}&theme=thermal&mode=dark")
    page.wait_for_selector(READY, timeout=30000)
    s.idle(300)
    undo = page.evaluate("""() => { const b = document.querySelector("button[aria-label='Undo']")
        return b ? { title: b.title, disabled: b.disabled, url: location.search } : null }""")
    s.checks["snapshot_opens"] = {"snapshot": snap, "branch": k, "undo": undo}
    if not undo or undo["disabled"] or not undo["title"].startswith("Undo: Open"):
        s.errors.append(f"snapshot {snap} did not open with its edit in the undo history: {undo}")


# ---- the Runs page and the interface checks (U1-U5) ---------------------------------------------------------------
RUNS_THEMES = ALL
SWEEP = ROOT / "examples" / "sweeps" / "corridor.yaml"
TUNE = ROOT / "examples" / "tune" / "first-overload.yaml"
SHOWS_AT_ONCE = {"solve", "lab"}  # every other tool on a fresh Texas2k has nothing to show yet: an empty state


def agent_runs(s: Smoke) -> dict:
    """An agent's work for the Runs page: the corridor sweep and the first-overload tune through the CLI, named `e2e-…`
    and run on the running API's own data (GET /api/agent `data` and `agent_data`). `runs_cleanup` removes them."""
    import subprocess

    import yaml

    a = s.page.request.get(f"{URL}/api/agent").json()
    env = {**os.environ, "CHATLMP_DATA": a["data"], "CHATLMP_AGENT_DATA": a["agent_data"]}
    snaps = {r["id"] for r in s.page.request.get(f"{URL}/api/runs?kind=snapshot&limit=10000").json()["runs"]}
    made = {"agent_data": a["agent_data"], "snapshots": snaps, "runs": {}}
    for kind, path in (("sweep", SWEEP), ("tune", TUNE)):
        spec = yaml.safe_load(path.read_text())
        spec["name"] = f"e2e-{spec['name']}"
        t0 = time.perf_counter()
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", kind, "run", "--input", json.dumps({"spec": spec})],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=900)
        s.checks.setdefault("agent_runs", {})[kind] = {"exit": p.returncode, "s": round(time.perf_counter() - t0, 1)}
        if p.returncode != 0:
            s.errors.append(f"`chatlmp {kind} run` exited {p.returncode}: {p.stdout[-400:]}")
        else:
            made["runs"][kind] = json.loads(p.stdout)["run"]
    return made


def runs_cleanup(s: Smoke, made: dict) -> None:
    """Remove the e2e's runs and the snapshots opening them stored, so the run leaves nothing on the server's Runs
    page (their solves stay in the result cache)."""
    import shutil

    root = Path(made["agent_data"])
    for rid in made["runs"].values():
        if rid and (root / "runs" / rid / "job.json").is_file():
            shutil.rmtree(root / "runs" / rid)
    gone = []
    for r in s.page.request.get(f"{URL}/api/runs?kind=snapshot&limit=10000").json()["runs"]:
        f = root / "snapshots" / f"{r['id']}.json"
        if r["id"] not in made["snapshots"] and "e2e-" in (r.get("label") or "") and f.is_file():
            f.unlink()
            gone.append(r["id"])
    s.checks["runs_cleanup"] = {"runs": sorted(made["runs"].values()), "snapshots": len(gone)}


INDEX_URL = re.compile(r"/api/runs\?")  # the index, not one run's detail
EMPTY_INDEX = {"runs": [], "total": 0, "matched": 0, "counts": {"kind": {}, "state": {}}, "cases": [], "kinds": {},
               "active": 0, "root": "", "examples": ["chatlmp sweep run examples/sweeps/corridor.yaml",
                                                     "chatlmp n1 --case texas2k --detach"]}


def runs_resilience(s: Smoke) -> None:
    """U1 "live progress with refresh": one failed poll shows a one-line notice over the last index and the page keeps
    polling until the API answers again. U4: with no runs the page shows two example commands and the MCP connect
    line. Both with their text at 4.5:1 (U6)."""
    page = s.page
    out: dict = {}
    s.provoking.append("status of 503")
    page.route(INDEX_URL, lambda r: r.fulfill(status=503, body="restarting"))
    page.click(".runs .page-ctl .btn")  # Refresh
    page.wait_for_selector(".runs-stale", timeout=10000)
    out["stale"] = page.inner_text(".runs-stale")[:80]
    out["stale_contrast"] = page.evaluate(CONTRAST, ".runs-stale")
    out["table_kept"] = page.evaluate("() => document.querySelectorAll('.runs-tbl tbody tr').length")
    page.unroute(INDEX_URL)
    t0 = time.perf_counter()
    page.wait_for_selector(".runs-stale", state="detached", timeout=20000)  # the next poll, about 5 s later
    out["recovered_s"] = round(time.perf_counter() - t0, 1)
    s.provoking.remove("status of 503")
    if not out["table_kept"]:
        s.errors.append(f"a failed poll emptied the Runs table: {out}")
    page.route(INDEX_URL, lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(EMPTY_INDEX)))
    page.click(".runs .page-ctl .btn")
    page.wait_for_selector(".runs-empty", timeout=10000)
    out["empty"] = page.evaluate("""() => ({ examples: [...document.querySelectorAll('.runs-empty .btn')].some(b => b.textContent === 'Copy example commands'),
        connect: !!document.querySelector('.runs-empty .btn.primary'), code: document.querySelectorAll('.runs-empty code').length })""")
    out["empty"]["commands"] = copied_by(page, ".runs-empty .btn:has-text('Copy example commands')").splitlines() if out["empty"]["examples"] else []
    out["empty_contrast"] = page.evaluate(CONTRAST, ".runs-empty")
    page.unroute(INDEX_URL)
    page.click(".runs .page-ctl .btn")
    page.wait_for_selector(".runs-tbl tbody tr", timeout=10000)
    if len(out["empty"]["commands"]) != 2 or not out["empty"]["connect"] or out["empty"]["code"]:
        s.errors.append(f"the empty Runs page does not copy its two commands, lacks the connect line, or prints a command: {out['empty']}")
    for k in ("stale_contrast", "empty_contrast"):
        if out[k]["low"]:
            s.errors.append(f"U6: Runs {k.split('_')[0]} text below 4.5:1: {out[k]['low']}")
    s.checks["runs_resilience"] = out


def runs_page(s: Smoke, combos: list[tuple[str, str]]) -> None:
    """The Runs page (R): it lists the agent's sweep and tune and the hand-off snapshot; the Sweep filter keeps only
    sweeps; the sweep's detail draws its top metric against a parameter; "Open scenario … in Network view" opens that
    scenario on the map with its edits in the undo history, and R comes back."""
    page = s.page
    made = agent_runs(s)
    sweep = made["runs"].get("sweep")
    try:
        _runs_page(s, combos, sweep)
    finally:
        runs_cleanup(s, made)


def _runs_page(s: Smoke, combos: list[tuple[str, str]], sweep: str | None) -> None:
    page = s.page
    row = f".runs-tbl tbody tr[data-id='{sweep}']" if sweep else ".runs-tbl tbody tr[data-kind=sweep]"
    for i, (theme, mode) in enumerate(combos):
        tag = f"{theme}-{mode}"
        page.goto(f"{URL}/?view=runs&case=texas2k&theme={theme}&mode={mode}")  # a case: with no default, the welcome view opens
        page.wait_for_selector(".runs-tbl tbody tr", timeout=60000)
        kinds = page.evaluate("() => [...document.querySelectorAll('.runs-tbl tbody tr')].map(r => r.dataset.kind)")
        page.click(".runs-filters .pchip[data-kind=sweep]")
        page.wait_for_function("() => { const r = [...document.querySelectorAll('.runs-tbl tbody tr')]; "
                               "return r.length > 0 && r.every(x => x.dataset.kind === 'sweep') }", timeout=15000)
        page.click(row)
        page.wait_for_selector(".run-detail-body[data-kind=sweep] .run-chart svg path", timeout=60000)
        page.wait_for_timeout(700)
        contrast = page.evaluate(CONTRAST, ".page.runs")
        s.checks.setdefault("runs_contrast", {})[tag] = contrast["min"]
        if contrast["low"]:
            s.errors.append(f"U6 {tag}: Runs page text below 4.5:1: {contrast['low']}")
        detail = page.evaluate("""() => ({ metrics: document.querySelectorAll('.run-metrics tbody tr').length,
            scenarios: document.querySelectorAll('.run-scen tbody tr').length,
            printed: document.querySelectorAll('.run-detail-body pre, .run-detail-body code').length,
            filtered: [...document.querySelectorAll('.runs-tbl tbody tr')].map(r => r.dataset.kind) })""")
        if i == 0:
            detail["reproduce"] = copied_by(page, ".run-actions button:has-text('Copy command')")
        s.shot(f"{tag}-runs")
        if i == 0:
            s.checks["runs_page"] = {"kinds": sorted(set(kinds)), "rows": len(kinds), **detail}
            missing = {"sweep", "tune", "snapshot"} - set(kinds)
            if missing:
                s.errors.append(f"Runs page does not list {sorted(missing)}: {kinds}")
            if (not detail["metrics"] or not detail["scenarios"] or "chatlmp sweep run" not in (detail["reproduce"] or "")
                    or detail["printed"]):
                s.errors.append(f"sweep detail incomplete, or it prints a command: {detail}")
            runs_resilience(s)
            page.click(row)
            page.wait_for_selector(".run-detail-body[data-kind=sweep] .run-scen tbody tr", timeout=60000)
        page.click(".run-scen tbody tr:nth-child(2)")
        label = page.inner_text(".run-actions .btn.primary")
        page.click(".run-actions .btn.primary")
        page.wait_for_selector(".rail", timeout=60000)
        page.wait_for_function("""() => { const b = document.querySelector("button[aria-label='Undo']")
            return b && !b.disabled && !document.querySelector('.case-status') }""", timeout=60000)
        s.idle(600)
        opened = page.evaluate("""() => ({ undo: document.querySelector("button[aria-label='Undo']").title,
            url: location.search, case: document.querySelector('.case-pick select')?.value })""")
        if i == 0:
            s.checks["runs_open"] = {"button": label, **opened}
            s.page.wait_for_function("() => window.__gridMap && window.__gridMap.isStyleLoaded()", timeout=30000)
            s.shot(f"{tag}-runs-opened")
        if not opened["undo"].startswith("Undo:") or any(k in opened["url"] for k in ("snapshot", "run", "view")):
            s.errors.append(f"a sweep scenario did not open with its edits undoable: {opened}")
        s.key("r")
        page.wait_for_selector(".runs .runs-tbl", timeout=30000)
        s.checks.setdefault("runs_key", True)


def tool_states(s: Smoke) -> None:
    """U4: on a fresh Texas2k every tool panel has a status chip in its header, and a tool with nothing to show yet has
    one one-line empty state with its next action. U6: the panel's and the top bar's text at 4.5:1."""
    page = s.page
    out = {}
    s.open("thermal", "dark", "solve")
    rail = [t["id"] for t in s.rail()]  # Texas2k's rail, in order, as the UI under test registered it
    for t in rail:
        s.open("thermal", "dark", t)
        info = page.evaluate("""() => ({ status: document.querySelector('.panel-h .tool-status')?.textContent ?? null,
            case: document.querySelector('.panel-h .panel-case')?.textContent ?? null,
            empty: [...document.querySelectorAll('.panel .empty-state')].map(e => ({ text: e.querySelector('p')?.innerText ?? '',
              next: e.querySelector('.empty-next')?.textContent ?? null })),
            rail: document.querySelectorAll('.rail .rail-btn').length - 1 })""")
        info["contrast"] = page.evaluate(CONTRAST, ".panel, .topbar")
        info["expects_empty"] = t not in SHOWS_AT_ONCE
        out[t] = info
        if info["contrast"]["low"]:
            s.errors.append(f"U6: {t} panel or top bar text below 4.5:1: {info['contrast']['low']}")
        if not info["status"] or not info["case"]:
            s.errors.append(f"{t} panel header lacks its status chip or case: {info}")
        if info["expects_empty"]:
            e = info["empty"]
            if len(e) != 1 or not e[0]["next"] or "\n" in e[0]["text"].strip():
                s.errors.append(f"{t}: expected one one-line empty state with a next action, got {e}")
    s.checks["tool_states"] = out
    if out["solve"]["rail"] != len(rail):
        s.errors.append(f"the Texas2k rail draws {out['solve']['rail']} tools; the registry offers {len(rail)}: {rail}")


# The UI copies commands instead of printing them: a stand-in clipboard on the page records what a click copies
# (headless Chromium refuses the real one), through writeText or a ClipboardItem write.
CLIPBOARD_STUB = """() => {
    window.__copied = []
    const c = { writeText: async (t) => { window.__copied.push(String(t)) },
        write: async (items) => { for (const it of items) window.__copied.push(await (await it.getType('text/plain')).text()) } }
    Object.defineProperty(navigator, 'clipboard', { configurable: true, get: () => c })
}"""


def copied_by(page, selector: str, timeout: int = 10000) -> str:
    """The text a click on `selector` puts on the clipboard."""
    page.evaluate(CLIPBOARD_STUB)
    page.click(selector)
    page.wait_for_function("() => window.__copied.length > 0", timeout=timeout)
    return page.evaluate("() => window.__copied[window.__copied.length - 1]")


# U6: the WCAG contrast of every piece of text under `root` against what it is drawn on (each ancestor's background
# composited, alpha included): 4.5:1, or 3:1 for large text; disabled controls are exempt, as WCAG says.
CONTRAST = """(root) => {
    // rgb()/rgba(), and color(srgb r g b / a), which is how the browser reports a color-mix() surface
    const rgba = (c) => { const m = c.match(/^(rgba?|color)\\((?:srgb )?([^)]+)\\)/); if (!m) return null
        const v = m[2].split(/[ ,\\/]+/).filter(Boolean).map(Number), k = m[1] === 'color' ? 255 : 1
        return [v[0] * k, v[1] * k, v[2] * k, v.length > 3 ? v[3] : 1] }
    const over = (top, under) => { const a = top[3]; return [0, 1, 2].map(i => top[i] * a + under[i] * (1 - a)).concat(1) }
    const lum = (c) => { const f = (x) => { x /= 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4 }
        return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]) }
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)]; return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05) }
    const ground = (el) => { const layers = []
        for (let e = el; e; e = e.parentElement) { const c = rgba(getComputedStyle(e).backgroundColor); if (c && c[3] > 0) layers.push(c); if (c && c[3] >= 1) break }
        let bg = [255, 255, 255, 1]; for (const c of layers.reverse()) bg = over(c, bg); return bg }
    const out = []; let min = Infinity
    for (const el of document.querySelectorAll(root)) for (const e of [el, ...el.querySelectorAll('*')]) {
        if (e.closest('svg') || e.closest(':disabled') || !e.getClientRects().length) continue
        const text = [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim()
        if (!text) continue
        const cs = getComputedStyle(e)
        if (cs.visibility === 'hidden' || +cs.opacity === 0) continue
        const bg = ground(e), fg = over(rgba(cs.color), bg), r = ratio(fg, bg)
        const px = parseFloat(cs.fontSize), bold = +cs.fontWeight >= 700
        const need = px >= 24 || (bold && px >= 18.66) ? 3 : 4.5
        min = Math.min(min, r)
        if (r < need) out.push({ text: text.slice(0, 40), ratio: +r.toFixed(2), need, cls: e.className || e.tagName.toLowerCase() })
    }
    return { min: +min.toFixed(2), low: out.slice(0, 12) }
}"""


LAYOUT = """() => {
  const bar = document.querySelector('.topbar'), br = bar.getBoundingClientRect(), bad = []
  if (document.documentElement.scrollWidth > innerWidth) bad.push('the page scrolls sideways')
  const kids = [...bar.children].filter(e => e.getBoundingClientRect().width > 0)
  kids.forEach((e, i) => { const r = e.getBoundingClientRect(), n = kids[i + 1]
    if (r.right > br.right + 0.5 || r.left < br.left - 0.5) bad.push('outside the bar: ' + e.className)
    if (n && r.right > n.getBoundingClientRect().left + 0.5) bad.push('overlap: ' + e.className + ' / ' + n.className) })
  const row = bar.querySelector('.summary'), shown = row ? [...row.children].filter(e => getComputedStyle(e).display !== 'none') : []
  if (row) { const rr = row.getBoundingClientRect()
    shown.forEach((e, i) => { const r = e.getBoundingClientRect(), n = shown[i + 1]
      if (e.scrollWidth > e.clientWidth + 1) bad.push('clipped: ' + e.textContent)
      if (r.left < rr.left - 0.5 || r.right > rr.right + 0.5) bad.push('cut off: ' + e.textContent)
      if (n && r.right > n.getBoundingClientRect().left + 0.5) bad.push('overlap: ' + e.textContent) }) }
  return { bad, shown: shown.map(e => e.querySelector('.ro-l')?.textContent ?? e.textContent), readouts: row ? row.children.length : 0 }
}"""


def viewport(s: Smoke) -> None:
    """U5: no top-bar overflow, overlap or sideways scroll at 1280×800 and 1440×900, on the network view of each case
    and on every page the registry lists (`Registry.viewport`: the core's Texas2k and Runs, an extension's own). Readouts the bar has no room for drop out, lowest priority first."""
    page = s.page
    cases = {c["id"] for c in page.request.get(f"{URL}/api/cases").json()["cases"] if c["available"]}
    # the core's rows and its extensions' (`Registry.viewport`), each only where the UI under test registered its tool
    # or page (CHATLMP_UI_EXT) and its own gate passes: without its data a page answers 503, a console error
    reg = s.registered()
    views = [r for r in sorted(registry().viewport_rows, key=lambda r: r.order)
             if (r.tool is None or r.tool in reg["tools"]) and (r.view is None or r.view in reg["views"])
             and (r.case is None or r.case in cases) and not (r.gate and r.gate(s))]
    out = {}
    for w, h in [(1280, 800), (1440, 900)]:
        page.set_viewport_size({"width": w, "height": h})
        for case, tool, view in ((r.case, r.tool, r.view) for r in views):
            key = f"{case or view}-{w}"
            if case:
                page.goto(f"{URL}/?case={case}&theme=thermal&mode=dark&tool={tool}&solve=ac")
            else:
                page.goto(f"{URL}/?view={view}&case=texas2k&theme=thermal&mode=dark")
            page.wait_for_selector(f"{READY}, .page .error-state, .page .empty-state", timeout=240000)
            if case:
                s.idle(1500)
            page.wait_for_timeout(800)
            out[key] = page.evaluate(LAYOUT)
            if out[key]["bad"]:
                s.errors.append(f"top bar at {w}×{h} on {case or view}: {out[key]['bad']}")
    page.set_viewport_size({"width": 1440, "height": 900})
    s.checks["viewport"] = out


PROBE = """async () => {
  // the app's own Preact (the dev server's pre-bundled copy) and the inspector registry, as an extension's section uses them
  const main = await (await fetch('/src/main.tsx')).text()
  const { h, Fragment } = await import(main.match(/from\\s+["']([^"']*\\/preact\\.js[^"']*)["']/)[1])
  const reg = await import('/src/ui/inspector-registry.ts')
  reg.registerInspectorSection({ kind: 'branch', order: 99, id: 'e2e-probe',
    Component: (p) => h(Fragment, null, h('dt', { class: 'e2e-probe' }, 'Probe'), h('dd', { class: 'e2e-probe-v' }, 'branch ' + p.id)) })
  reg.registerInspectorAction({ kind: 'branch', order: 99, id: 'e2e-probe-btn', Component: (p) => h('button', { class: 'btn e2e-probe-btn' }, 'Probe ' + p.id) })
  reg.registerInspectorSection({ kind: 'sub', order: 99, id: 'e2e-probe-sub', block: true, Component: (p) => h('div', { class: 'e2e-probe-sub' }, 'station ' + p.id) })
}"""


# the midpoint of the longest 345 kV line in view, where the map's own pick returns that branch and no station
CLEAR_345 = """() => { const m = window.__gridMap, out = []
    for (const f of m.querySourceFeatures('branches')) { if (f.properties.cls !== 4 || f.properties.off !== 0) continue
      const c = f.geometry.coordinates, a = m.project(c[0]), b = m.project(c[c.length - 1])
      const x = (a.x + b.x) / 2, y = (a.y + b.y) / 2
      if (x > 480 && x < 1000 && y > 140 && y < 820) out.push({ x, y, k: f.properties.k, len: Math.hypot(a.x - b.x, a.y - b.y) }) }
    out.sort((p, q) => q.len - p.len)
    for (const o of out) {
      const box = [[o.x - 8, o.y - 8], [o.x + 8, o.y + 8]]
      if (m.queryRenderedFeatures(box, { layers: ['sub'] }).length) continue
      const hits = m.queryRenderedFeatures(box, { layers: ['branch-hit'] })
      if (hits.length && hits.every(h => h.properties.k === o.k)) return o }
    return null }"""


def inspector_extension(s: Smoke) -> None:
    """A section and an action registered through ui/inspector-registry.ts render in the Branch inspector (in its details
    and its action row) for the branch clicked, and a section in the Substation inspector."""
    page = s.page
    s.open("thermal", "dark", "solve", solve="dc")
    page.evaluate(PROBE)
    # the midpoint of the longest 345 kV line in view, where the map's own pick returns that branch and no station
    xy = page.evaluate(CLEAR_345)
    if xy is None:
        s.errors.append("no clear 345 kV line to click for the inspector extension check")
        return
    page.mouse.click(xy["x"], xy["y"])
    page.wait_for_selector(".inspector .e2e-probe", timeout=15000)
    got = page.evaluate("""() => ({ value: document.querySelector('.inspector dl.kv .e2e-probe-v')?.textContent,
        action: document.querySelector('.inspector .insp-actions .e2e-probe-btn')?.textContent })""")
    s.key("Escape")
    # and the substation inspector: the station at one end of that line
    end = page.evaluate("""(k) => { const m = window.__gridMap
        for (const f of m.queryRenderedFeatures({ layers: ['sub'] })) { const p = m.project(f.geometry.coordinates)
          if (p.x > 480 && p.x < 1000 && p.y > 140 && p.y < 820) return { x: p.x, y: p.y } }
        return null }""", xy["k"])
    if end:
        page.mouse.click(end["x"], end["y"])
        page.wait_for_selector(".inspector .e2e-probe-sub", timeout=15000)
        # a block section: after the details, never inside their `dl`
        got["sub"] = page.evaluate("() => { const e = document.querySelector('.inspector .e2e-probe-sub')\n"
                                   "  return e && !e.closest('dl') ? e.textContent : null }")
        s.key("Escape")
    s.checks["inspector_extension"] = {"branch": xy["k"], **got}
    if got["value"] != f"branch {xy['k']}" or got["action"] != f"Probe {xy['k']}" or not (got.get("sub") or "").startswith("station "):
        s.errors.append(f"registered inspector sections or action did not render: {got}")


# ---- the inspector's edits and the edit list ------------------------------------------------------------------------
EDIT_THEMES = [("thermal", "dark"), ("transit", "light")]  # one dark and one light, each quick run included


def _station_with_units(s: Smoke) -> dict | None:
    """A Texas2k station with two units on, one of them dispatched above 80% of its Pmax with a Pmin below that (its
    80% derate clips its dispatch), as the map numbers stations (ui store.ts `topo`: by first appearance)."""
    sess = s.page.request.post(f"{URL}/api/sessions", data={"case": "texas2k", "mode": "dc"}).json()
    net, st = sess["network"], sess["state"]
    idx: dict[int, int] = {}
    for key in net["buses"]["sub"]:
        idx.setdefault(key, len(idx))
    at: dict[int, list[int]] = {}
    gens = net["gens"]
    for g, b in enumerate(gens["bus"]):
        if st["gen_on"][g] and gens["pmax"][g] > 50:
            at.setdefault(net["buses"]["sub"][b], []).append(g)
    for key, gs in at.items():
        hot = [g for g in gs if st["pg"][g] > 0.85 * gens["pmax"][g] and gens["pmin"][g] < 0.75 * gens["pmax"][g]]
        if len(gs) >= 2 and hot:
            b = gens["bus"][hot[0]]
            return {"s": idx[key], "derate": hot[0], "trip": next(g for g in gs if g != hot[0]),
                    "lon": net["buses"]["lon"][b], "lat": net["buses"]["lat"][b]}
    return None


def _loading(page: Page) -> float | None:
    t = page.evaluate("() => document.querySelectorAll('.inspector .insp-big b')[1]?.textContent")
    try:
        return float(t.replace("%", "").replace(",", ""))
    except (AttributeError, ValueError):
        return None


def edit_list(s: Smoke, theme: str, mode: str) -> None:
    """The inspector's edits and the edit list: a 345 kV line derated to 80% from its inspector (its DC loading rises by
    1/0.8 and ⌘Z restores it exactly), a unit derated to 80% (its dispatch clips) and another tripped at one station, then
    the list: three edits in order with their labels, Copy as CLI (the command the API gives for those edits), one edit
    removed and put back, Save as snapshot, and the map's marks in the legend. Screenshots for the docs."""
    page = s.page
    tag = f"{theme}-{mode}"
    s.open(theme, mode, "solve", solve="dc")
    out: dict = {}
    xy = page.evaluate(CLEAR_345)
    if xy is None:
        s.errors.append(f"edit list {tag}: no clear 345 kV line to click")
        return
    page.mouse.click(xy["x"], xy["y"])
    page.wait_for_selector(".inspector .ed-branch input[data-ed=rate]", timeout=15000)
    s.idle(400)
    rate0, load0 = page.input_value(".ed-branch input[data-ed=rate]"), _loading(page)
    page.click(".ed-branch [data-pick=rate-80]")
    page.wait_for_function("() => document.querySelector('.edits-n')?.textContent === '1'", timeout=15000)
    page.wait_for_function("(r) => document.querySelector('.ed-branch input[data-ed=rate]')?.value !== r", arg=rate0, timeout=15000)
    s.idle(400)
    out["branch"] = {"k": xy["k"], "rate": [rate0, page.input_value(".ed-branch input[data-ed=rate]")], "loading": [load0, _loading(page)],
                     "case_hint": page.evaluate("() => document.querySelector('.ed-branch .ed-base')?.textContent")}
    page.wait_for_function("() => !document.querySelector('.toast')", timeout=15000)
    page.click(".ed-branch .ed-more summary")  # the impedance under its disclosure, for the docs
    page.wait_for_selector(".ed-branch input[data-ed=x]", timeout=5000)
    s.shot(f"{tag}-edit-branch")
    page.click(".ed-branch .ed-more summary")
    # an edited field keeps a visible focus ring (its border is the edit colour)
    page.focus(".ed-branch input[data-ed=rate]")
    out["focus_ring"] = page.evaluate("""() => { const e = document.activeElement, cs = getComputedStyle(e)
        return { edited: !!e.closest('.ed-f.edited'), outline: cs.outlineStyle, width: cs.outlineWidth } }""")
    page.evaluate("() => document.activeElement?.blur()")
    s.key("Meta+z")
    page.wait_for_function("() => !document.querySelector('.edits-n')", timeout=15000)
    page.wait_for_function("(r) => document.querySelector('.ed-branch input[data-ed=rate]')?.value === r", arg=rate0, timeout=15000)
    s.idle(400)
    out["branch"]["undone"] = {"rate": page.input_value(".ed-branch input[data-ed=rate]"), "loading": _loading(page)}
    # a typed share and Enter: the field keeps its node and its focus across the edit it sends (and its reply)
    page.click(".ed-branch input[data-ed=rate]")
    page.evaluate("() => { document.activeElement.__smokeMark = 1 }")
    page.fill(".ed-branch input[data-ed=rate]", "70%")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelector('.edits-n')?.textContent === '1'", timeout=15000)
    page.wait_for_function("(r) => document.querySelector('.ed-branch input[data-ed=rate]')?.value !== r", arg=rate0, timeout=15000)
    s.idle(400)
    out["enter"] = page.evaluate("""() => { const e = document.activeElement
        return { same_node: !!e && e.__smokeMark === 1, field: e?.dataset?.ed ?? e?.tagName, value: e?.value } }""")
    page.evaluate("() => document.activeElement?.blur()")  # ⌘Z inside a field is the field's own undo
    s.key("Meta+z")
    page.wait_for_function("() => !document.querySelector('.edits-n')", timeout=15000)
    page.wait_for_function("(r) => document.querySelector('.ed-branch input[data-ed=rate]')?.value === r", arg=rate0, timeout=15000)
    s.idle(300)
    page.click(".ed-branch [data-pick=rate-80]")
    page.wait_for_function("() => document.querySelector('.edits-n')?.textContent === '1'", timeout=15000)
    s.idle(300)
    # a station: one unit derated to 80% (its dispatch clips), another tripped
    st = _station_with_units(s)
    if st is None:
        s.errors.append(f"edit list {tag}: no Texas2k station with two units to edit")
        return
    s.key("Escape")
    page.evaluate("(c) => window.__gridMap.jumpTo({ center: c, zoom: 9 })", [st["lon"], st["lat"]])
    page.wait_for_timeout(1500)
    sxy = page.evaluate("""(id) => { const m = window.__gridMap
        for (const f of m.queryRenderedFeatures({ layers: ['sub'] })) if (Number(f.properties.s) === id) {
          const p = m.project(f.geometry.coordinates); return { x: p.x, y: p.y } }
        return null }""", st["s"])
    if sxy is None:
        s.errors.append(f"edit list {tag}: station {st['s']} could not be clicked")
        return
    page.mouse.click(sxy["x"], sxy["y"])
    unit, other = f".ed-unit[data-gen='{st['derate']}']", f".ed-unit[data-gen='{st['trip']}']"
    page.wait_for_selector(f"{unit} [data-pick=pmax-80]:not([disabled])", timeout=15000)
    s.idle(300)
    p0 = page.text_content(f"{unit} .gen-p")
    page.click(f"{unit} [data-pick=pmax-80]")
    page.wait_for_function("() => document.querySelector('.edits-n')?.textContent === '2'", timeout=15000)
    page.click(f"{other} button:has-text('Trip')")
    page.wait_for_function("() => document.querySelector('.edits-n')?.textContent === '3'", timeout=15000)
    s.idle(400)
    out["units"] = {"derated": [p0, page.text_content(f"{unit} .gen-p")], "tripped": page.text_content(f"{other} .gen-p")}
    # the list, one click from the top bar
    page.click(".edits-btn")
    page.wait_for_selector(".edits-pop .edit-item", timeout=10000)
    labels = page.evaluate("() => [...document.querySelectorAll('.edits-pop .edit-t')].map(e => e.textContent)")
    cli = copied_by(page, ".edits-pop .edits-actions button:has-text('Copy as CLI')")
    api_cli = page.request.post(f"{URL}/api/sessions/{s.sid}/reproduce", data={"command": "dc"}).json().get("cli")
    page.click(".edits-pop .edit-item:nth-child(2) .edit-x")
    page.wait_for_selector(".edits-removed", timeout=15000)
    s.idle(300)
    removed = page.evaluate("() => [...document.querySelectorAll('.edits-pop .edit-t')].map(e => e.textContent)")
    page.click(".edits-removed button:has-text('Put back')")
    page.wait_for_function("() => document.querySelectorAll('.edits-pop .edit-item').length === 3 && !document.querySelector('.edits-removed')",
                           timeout=15000)
    s.idle(300)
    back = page.evaluate("() => [...document.querySelectorAll('.edits-pop .edit-t')].map(e => e.textContent)")
    page.click(".edits-actions button:has-text('Save as snapshot')")
    page.fill(".edits-save input", "line and unit derates")  # one label: the same edits are one snapshot in every theme
    page.click(".edits-save button[type=submit]")
    page.wait_for_selector(".edits-saved", timeout=15000)
    saved = page.text_content(".edits-saved b")
    page.wait_for_function("() => !document.querySelector('.toast')", timeout=20000)
    legend = page.evaluate("() => document.querySelector('.lg-edits')?.innerText ?? ''")
    marks = page.evaluate("() => window.__gridMap.getSource('edited').serialize().data.features.length")
    page.evaluate("() => { document.querySelector('.inspector').scrollTop = 0 }")
    s.shot(f"{tag}-edit-list")
    # narrower windows: the drawer never lies over the tool panel (below 1,100 px it takes the inspector's place)
    out["narrow"] = {}
    for w, h in ((1024, 768), (1100, 800), (1180, 800)):
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(400)
        out["narrow"][w] = page.evaluate("""() => { const r = (q) => document.querySelector(q)?.getBoundingClientRect()
            const d = r('.edits-pop'), p = r('.panel.open'), i = r('.inspector')
            return { panel: !!p, inspector: !!i, overlap: !!(d && p) && d.left < p.right && d.right > p.left,
                     on_screen: !!d && d.left >= 0 && d.right <= innerWidth } }""")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(400)
    s.key("Escape")
    out.update(labels=labels, cli=cli, api_cli=api_cli, removed=removed, back=back, saved=saved, legend=legend, marks=marks)
    s.checks[f"edit_list_{tag}"] = out
    b = out["branch"]
    ok = (b["loading"][0] and b["loading"][1] and abs(b["loading"][1] - b["loading"][0] / 0.8) <= 0.15
          and b["undone"] == {"rate": b["rate"][0], "loading": b["loading"][0]} and (b["case_hint"] or "").startswith("case ")
          and out["units"]["derated"][0] != out["units"]["derated"][1] and out["units"]["tripped"].startswith("off")
          and len(labels) == 3 and "rating" in labels[0] and labels[0].endswith("(80%)") and "capacity" in labels[1]
          and labels[1].endswith("(80%)") and labels[2].endswith(": off")
          and cli == api_cli and cli.startswith("chatlmp dc --case texas2k --edit ") and cli.count("--edit ") == 3
          and removed == [labels[0], labels[2]] and back == labels and (saved or "").startswith("Saved as a snapshot")
          and "edited branch" in legend and "edited unit" in legend and marks >= 2
          and out["focus_ring"]["edited"] and out["focus_ring"]["outline"] != "none" and out["focus_ring"]["width"] != "0px"
          and out["enter"]["same_node"] and out["enter"]["field"] == "rate"
          and all(v["panel"] and v["inspector"] and not v["overlap"] and v["on_screen"] for v in out["narrow"].values()))
    if not ok:
        s.errors.append(f"edit list {tag}: {json.dumps(out, default=str)[:900]}")


def edit_contrast(s: Smoke) -> None:
    """With edits on screen (a snapshot of a derated line and a tripped unit), in every theme and mode: the top bar's edit
    count, the edit list, the branch editor and the legend's marks keep their text at 4.5:1 (WCAG AA)."""
    page, api = s.page, s.page.request
    sess = api.post(f"{URL}/api/sessions", data={"case": "texas2k", "mode": "dc"}).json()
    sid, br = sess["network"]["session"], sess["network"]["branches"]
    k = next(i for i, (kv, kind, rate) in enumerate(zip(br["kv"], br["kind"], br["rate"])) if kv == 345 and kind == "l" and rate)
    api.post(f"{URL}/api/sessions/{sid}/edit?solve=none", data={"op": "set", "branch": k, "rate": round(br["rate"][k] * 0.8, 2)})
    api.post(f"{URL}/api/sessions/{sid}/edit?solve=none", data={"op": "gen_status", "gen": 1, "on": False})
    snap = api.post(f"{URL}/api/sessions/{sid}/snapshot", data={"label": "edit contrast"}).json()["snapshot"]
    out: dict = {}
    for theme, mode in ALL:
        page.goto(f"{URL}/?snapshot={snap}&theme={theme}&mode={mode}&tool=solve&solve=dc")
        page.wait_for_selector(".edits-n", timeout=30000)
        s.idle(300)
        page.click(".edits-btn")
        page.wait_for_selector(".edits-pop .edit-item", timeout=10000)
        page.click(".edits-pop .edit-item:first-child .item-main")
        page.wait_for_selector(".inspector .ed-branch .ed-base", timeout=15000)
        page.wait_for_function("() => !document.querySelector('.toast')", timeout=20000)
        out[f"{theme}-{mode}"] = page.evaluate(CONTRAST, ".edits-btn, .edits-pop, .inspector .ed, .lg-edits")
        s.key("Escape")
    s.checks["edit_contrast"] = out
    low = {k: v["low"] for k, v in out.items() if v["low"]}
    if low:
        s.errors.append(f"edit list text below 4.5:1: {json.dumps(low)[:600]}")


# ---- the Build tool --------------------------------------------------------------------------------------------------
# A spot on empty map in west Texas, 14 px clear of every station and branch, inside the map between the panels.
EMPTY_SPOT = """() => { const m = window.__gridMap, p0 = m.project([-104.0, 32.2])
    const busy = (x, y) => m.queryRenderedFeatures([[x - 14, y - 14], [x + 14, y + 14]], { layers: ['sub', 'branch-hit'] }).length
    for (let r = 0; r < 420; r += 12) for (let a = 0; a < 6.28; a += 0.4) {
      const x = p0.x + r * Math.cos(a), y = p0.y + r * Math.sin(a)
      if (x < 470 || x > 1060 || y < 120 || y > 760 || busy(x, y)) continue
      const ll = m.unproject([x, y]); return { x, y, lon: ll.lng, lat: ll.lat } }
    return null }"""
# The drawn station nearest a point with at least `kv`, an added one or not (`user`), with units (`gen`), where a click
# picks it.
SUB_NEAR = """(q) => { const m = window.__gridMap; let best = null, d = Infinity
    for (const f of m.queryRenderedFeatures({ layers: ['sub'] })) {
      if (f.properties.kv < q.kv || (q.user != null && f.properties.user !== q.user) || (q.gen && !f.properties.gen)) continue
      const p = m.project(f.geometry.coordinates)
      if (p.x < 470 || p.x > 1060 || p.y < 120 || p.y > 820) continue
      const c = f.geometry.coordinates, dd = (c[0] - q.lon) ** 2 + (c[1] - q.lat) ** 2
      if (dd < d) { d = dd; best = { x: p.x, y: p.y, s: f.properties.s, name: f.properties.name } } }
    return best }"""


def _session_state(s: Smoke) -> dict:
    """The session's state (version aside) and its elements by key, as the server holds them."""
    api = s.page.request
    st = api.get(f"{URL}/api/sessions/{s.sid}/state").json()["state"]
    net = api.get(f"{URL}/api/sessions/{s.sid}/network").json()
    return {"state": json.dumps({k: v for k, v in st.items() if k != "version"}, sort_keys=True),
            "keys": {k: net[k]["key"] for k in ("buses", "branches", "gens")} | {"loads": net["loads"]["key"]},
            "removed": net["removed"]}


def _built(page: Page, prefix: str, before: str | None) -> str:
    """Wait for the Build panel's before/after line to name a new edit starting with `prefix`; return its label."""
    page.wait_for_function("([p, b]) => { const t = document.querySelector('.build-out b')?.textContent ?? ''\n"
                           "  return t.startsWith(p) && t !== b }", arg=[prefix, before or ""], timeout=20000)
    page.wait_for_function("() => !document.querySelector('.panel button[type=submit]:disabled')", timeout=20000)
    return page.text_content(".build-out b")


def build(s: Smoke, theme: str, mode: str, contrast: bool = False) -> None:
    """The Build tool (Z) on Texas2k (docs/flexibility.md, "The Build tool"), one check per interaction: its empty state
    (9); a substation on empty map and a line drawn to it (Connect: 3), each pulsing, moving the lines to Δ, drawn as
    added and read before and after (6); a load there cut off by removing that line, said out loud with Connect (7); a
    unit added at a station (1); a case branch, a unit and a bus removed from the inspectors (2). The changes list with
    readable labels, an add a later edit uses named instead of sent, and Copy as CLI the API's command; undo takes the session back to the case's exact state and
    elements. `contrast`: the panel, inspector and legend at 4.5:1 in all six theme × mode combinations."""
    page = s.page
    tag = f"{theme}-{mode}"
    out: dict = {}
    s.open(theme, mode, "solve", solve="dc")
    base = _session_state(s)
    s.key("z")
    page.wait_for_selector(".panel .build", timeout=10000)
    s.idle(300)
    out["key"] = page.text_content(".panel-h h2")
    out["empty"] = page.evaluate("() => [...document.querySelectorAll('.panel .empty-state p')].map(e => e.innerText)")
    out["chip"] = [page.text_content(".panel-h .tool-status")]
    # a substation on empty map, at 345 kV
    spot = page.evaluate(EMPTY_SPOT)
    if spot is None:
        s.errors.append(f"build {tag}: no empty spot on the map for a substation")
        return
    page.mouse.click(spot["x"], spot["y"])
    page.wait_for_selector(".build-new form", timeout=10000)
    page.fill(".build-new input[data-bf=kv]", "345")
    page.keyboard.press("Enter")
    label = _built(page, "Add bus", None)
    out["substation"] = {"label": label, "unlinked": page.is_visible(".build-at .build-note button:has-text('Connect')")}
    # Connect: a line from it to the nearest 345 kV station
    page.click(".build-at .build-note button:has-text('Connect')")
    page.wait_for_selector(".build-steps li.done", timeout=5000)
    to = page.evaluate(SUB_NEAR, {"lon": spot["lon"], "lat": spot["lat"], "kv": 345, "user": 0})
    page.mouse.click(to["x"], to["y"])
    page.wait_for_selector(".build-connect form", timeout=10000)
    out["connect"] = page.evaluate("""() => ({ kind: document.querySelector('.build-connect .bf-kind')?.dataset.kind,
        source: document.querySelector('.build-connect .bf-src')?.textContent ?? '',
        km: document.querySelector('.build-connect input[data-bf=km]')?.value,
        overlay: window.__gridMap.getSource('overlay').serialize().data.features.map(f => f.properties.role ?? 'link') })""")
    page.wait_for_function("() => !!document.activeElement?.closest('.build-connect form')", timeout=5000)  # the form takes the caret
    page.keyboard.press("Enter")
    label = _built(page, "Add line", label)
    page.wait_for_function("() => document.querySelector('.legend h3')?.textContent.startsWith('Δ')", timeout=10000)
    out["line"] = page.evaluate("""() => ({ delta: document.querySelector('.build-out .build-delta')?.textContent ?? '',
        pulse: window.__buildPulse && Date.now() - window.__buildPulse.at < 5000 ? window.__buildPulse.features : 0,
        legend: document.querySelector('.legend h3')?.textContent, built: document.querySelector('.lg-built')?.innerText ?? '',
        user: window.__gridMap.getSource('branches').serialize().data.features.filter(f => f.properties.user === 1).length })""")
    out["line"]["label"] = label
    # closer: the new substation, its line and the station at the other end (the screenshot's view)
    page.evaluate("([a, b]) => window.__gridMap.fitBounds([[Math.min(a.lon, b.lon), Math.min(a.lat, b.lat)], [Math.max(a.lon, b.lon), Math.max(a.lat, b.lat)]],"
                  " { padding: { top: 170, bottom: 220, left: 560, right: 460 }, maxZoom: 9, duration: 0 })",
                  [spot, page.evaluate("(s) => { const t = window.__gridMap.unproject([s.x, s.y]); return { lon: t.lng, lat: t.lat } }", to)])
    page.wait_for_timeout(2200)  # the pulse is two seconds
    # a load at the new substation, then the line removed from its inspector: the load is cut off, and the panel says so
    page.click(".panel .seg button[data-id=add]")
    xy = page.evaluate("(c) => { const p = window.__gridMap.project(c); return { x: p.x, y: p.y } }", [spot["lon"], spot["lat"]])
    page.mouse.click(xy["x"], xy["y"])
    page.wait_for_selector(".build-at form[data-form^=unit]", timeout=10000)
    page.click(".build-at .seg button[data-id=load]")
    page.fill(".build-at input[data-bf=mw]", "150")
    page.keyboard.press("Enter")
    label = _built(page, "Add load", label)
    page.wait_for_selector(".inspector .ed-load", timeout=15000)
    page.wait_for_function("() => !document.querySelector('.toast')", timeout=20000)
    s.idle(2200)
    s.shot(f"{tag}-build")
    # the substation's add, which the line uses, is not taken off alone: the list names the line, and nothing is sent
    puts: list[str] = []

    def on_put(r) -> None:
        if r.method == "PUT" and r.url.endswith("/edits"):
            puts.append(r.url)
    page.on("request", on_put)
    page.click(".build-changes .edit-item[data-op=add_bus] .edit-x")
    page.wait_for_function("() => [...document.querySelectorAll('.toast')].some(t => t.textContent.includes('take edit 2 off first'))", timeout=10000)
    out["dependent"] = {"toast": page.evaluate("() => [...document.querySelectorAll('.toast')].map(t => t.textContent).find(t => t.includes('take edit'))"),
                        "items": page.evaluate("() => document.querySelectorAll('.build-changes .edit-item').length"), "sent": len(puts)}
    page.remove_listener("request", on_put)
    page.wait_for_function("() => !document.querySelector('.toast')", timeout=20000)
    page.click(".build-changes .edit-item[data-op=add_branch] .item-main")
    page.wait_for_selector(".inspector [data-act=remove-branch]", timeout=10000)
    page.click(".inspector [data-act=remove-branch]")
    page.wait_for_selector(".build-out[data-islanded='1']", timeout=20000)
    label = page.text_content(".build-out b")
    out["island"] = page.evaluate("""() => ({ text: document.querySelector('.build-isl')?.innerText ?? '',
        chip: document.querySelector('.panel-h .tool-status')?.textContent })""")
    page.click(".build-isl button:has-text('Connect it back')")
    page.wait_for_selector(".build-steps li.done", timeout=5000)
    out["island"]["prefilled"] = page.text_content(".build-steps li.done b")
    page.evaluate("() => document.activeElement?.blur()")
    s.key("Escape")
    page.wait_for_function("() => !document.querySelector('.build-steps li.done')", timeout=5000)
    # a unit at a 345 kV station in the middle of the map; the inspector lists it with its Trip and Remove
    page.click(".panel .seg button[data-id=add]")
    mid = page.evaluate("() => { const c = window.__gridMap.getCenter(); return { lon: c.lng, lat: c.lat } }")
    st = page.evaluate(SUB_NEAR, {**mid, "kv": 345, "user": 0, "gen": 1})
    page.mouse.click(st["x"], st["y"])
    page.wait_for_selector(".build-at form[data-form^=unit]", timeout=10000)
    page.wait_for_selector(".inspector .ed-unit", timeout=15000)
    units = page.evaluate("() => document.querySelectorAll('.inspector .ed-unit').length")
    page.fill(".build-at input[data-bf=mw]", "400")
    page.keyboard.press("Enter")
    label = _built(page, "Add unit", label)
    page.wait_for_function("(n) => document.querySelectorAll('.inspector .ed-unit').length === n + 1", arg=units, timeout=15000)
    out["unit"] = {"label": label, "units": [units, units + 1]}
    # removals from the inspectors: one of the station's own units, then a bus with what goes with it
    page.click(".inspector .ed-unit:first-of-type [data-act=remove-gen]")
    label = _built(page, "Remove", label)
    page.click(".inspector [data-act=remove-bus]")
    page.wait_for_selector(".inspector .rm-bus", timeout=10000)
    out["remove_bus"] = page.evaluate("() => [...document.querySelectorAll('.inspector .rm-bus span')].map(e => e.innerText)")
    page.click(".inspector .rm-bus:last-child button")
    label = _built(page, "Remove bus", label)
    out["remove_bus_label"] = label
    # and a case branch: a clear 345 kV line, from its inspector
    s.key("Escape")
    s.key("0")  # the whole case again, where a clear 345 kV line is in view
    page.wait_for_function("() => !window.__gridMap.isMoving()", timeout=10000)
    page.wait_for_timeout(600)
    xy = page.evaluate(CLEAR_345)
    if xy is None:
        s.errors.append(f"build {tag}: no clear 345 kV line to remove")
        return
    page.mouse.click(xy["x"], xy["y"])
    page.wait_for_selector(".inspector [data-act=remove-branch]", timeout=10000)
    page.click(".inspector [data-act=remove-branch]")
    label = _built(page, "Remove", label)
    out["remove_branch"] = label
    out["chip"].append(page.text_content(".panel-h .tool-status"))
    # your changes: the edit list's added and removed elements, labelled; Copy as CLI is the API's command for them all
    out["labels"] = page.evaluate("() => [...document.querySelectorAll('.build-changes .edit-t')].map(e => e.textContent)")
    cli = copied_by(page, ".build-changes .edits-actions button:has-text('Copy as CLI')")
    api_cli = page.request.post(f"{URL}/api/sessions/{s.sid}/reproduce", data={"command": "dc"}).json().get("cli")
    out["cli"] = {"same": cli == api_cli, "edits": (cli or "").count("--edit ")}
    if contrast:
        out["contrast"] = {}
        for th, md in ALL:
            page.evaluate("() => document.activeElement?.blur()")
            for k, want in (("y", th), ("m", md)):
                for _ in range(3):
                    if page.evaluate(f"() => document.documentElement.dataset.{'theme' if k == 'y' else 'mode'}") == want:
                        break
                    s.key(k)
            page.wait_for_timeout(500)
            out["contrast"][f"{th}-{md}"] = page.evaluate(CONTRAST, ".panel, .inspector, .legend")
    # undo, edit by edit, back to the case
    n = int(page.text_content(".edits-n") or 0)
    for i in range(n):
        page.evaluate("() => document.activeElement?.blur()")
        s.key("Meta+z")
        page.wait_for_function("(left) => (Number(document.querySelector('.edits-n')?.textContent) || 0) === left", arg=n - i - 1, timeout=20000)
    s.idle(400)
    back = _session_state(s)
    out["undo"] = {"edits": n, "state": back["state"] == base["state"], "keys": back["keys"] == base["keys"], "removed": back["removed"]}
    out["empty_after"] = page.evaluate("() => document.querySelectorAll('.panel .empty-state').length")
    s.checks[f"build_{tag}"] = out
    low = {k: v["low"] for k, v in out.get("contrast", {}).items() if v["low"]}
    ok = (out["key"] == "Build" and len(out["empty"]) == 1 and out["empty"][0].startswith("Nothing built yet") and "\n" not in out["empty"][0]
          and out["chip"] == ["nothing built", out["chip"][1]] and out["chip"][1].endswith("changes")
          and out["substation"]["label"].startswith("Add bus") and out["substation"]["unlinked"]
          and out["connect"]["kind"] == "line" and "Source:" in out["connect"]["source"] and float(out["connect"]["km"] or 0) > 0
          and {"anchor", "sel", "link"} <= set(out["connect"]["overlay"])
          and out["line"]["pulse"] >= 1 and out["line"]["user"] >= 1 and "max loading" in out["line"]["delta"]
          and "load-weighted LMP $" in out["line"]["delta"]
          and out["dependent"]["toast"].startswith("Edit 2 (Add line") and "uses bus " in out["dependent"]["toast"]
          and out["dependent"]["items"] == 3 and out["dependent"]["sent"] == 0
          and out["line"]["legend"].startswith("Δ") and "added by you" in out["line"]["built"]
          and out["island"]["text"].startswith("It islands 1 bus, 150 MW unserved") and out["island"]["chip"] == "islands 1 bus"
          and out["island"]["prefilled"]
          and out["unit"]["label"].startswith("Add unit") and out["remove_bus_label"].startswith("Remove bus")
          and all(" kV · " in t and "branch" in t for t in out["remove_bus"]) and out["remove_branch"].startswith("Remove ")
          and len(out["labels"]) == 8 and all(t.startswith(("Add ", "Remove ")) for t in out["labels"])
          and out["cli"]["same"] and out["cli"]["edits"] == n
          and out["undo"]["state"] and out["undo"]["keys"] and out["undo"]["removed"] == {} and out["empty_after"] == 1 and not low)
    if not ok:
        s.errors.append(f"build {tag}: {json.dumps(out, default=str)[:1500]}")


def welcome_without_default(s: Smoke) -> None:
    """No default case (a fresh install, the core alone): the API marks no case `default` (simulated here by rewriting
    its reply, as the sandbox may have one), so a bare visit opens nothing (no session is created: Texas2k in
    particular never opens on its own) and the welcome view leads with any sections an extension puts first, then Start
    here with the sample cases."""
    page = s.page

    def no_default(route) -> None:
        r = route.fetch()
        body = r.json()
        for c in body["cases"]:
            c["default"] = False
        route.fulfill(response=r, json=body)

    posts: list[str] = []

    def on_request(req) -> None:
        if req.method == "POST" and req.url.split("?")[0].endswith("/api/sessions"):
            posts.append(req.url)

    page.route("**/api/cases", no_default)
    page.on("request", on_request)
    try:
        page.goto(f"{URL}/?theme=thermal&mode=dark")
        page.wait_for_selector(".welcome .case-item", timeout=30000)
        page.wait_for_timeout(2000)  # long enough for a boot that would open a case to have asked for its session
        out = page.evaluate("""(ready) => ({
            sections: [...document.querySelectorAll('.welcome .welcome-sec h3')].map(e => e.textContent),
            quick: [...document.querySelectorAll('.welcome .quick-btn b')].map(e => e.textContent),
            opened: new URL(location.href).searchParams.get('case'), network: !!document.querySelector(ready) })""", READY)
    finally:
        page.remove_listener("request", on_request)
        page.unroute("**/api/cases", no_default)
    out["sessions"] = len(posts)
    s.checks["welcome_no_default"] = out
    if posts or out["network"] or out["opened"]:
        s.errors.append(f"with no default case a bare visit opened one: {out}")
    # sections an extension puts before Start here (how to build its own case, say): `Registry.welcome_section`
    lead = [t for _, t, gate in sorted(registry().welcome_sections, key=lambda w: w[0]) if not (gate and gate(s))]
    lead.append("Start here")
    if out["sections"][:len(lead)] != lead:
        s.errors.append(f"with no default case the welcome view leads with {out['sections'][:2]}, not {lead}")
    titles = {c["id"]: c["title"] for c in page.request.get(f"{URL}/api/cases").json()["cases"]}
    if out["quick"][:3] != [titles.get("texas2k"), titles.get("ieee118"), "Open case…"]:
        s.errors.append(f"with no default case Start here offers {out['quick'][:3]}, not the samples then Open case…")


def palette_and_welcome(s: Smoke) -> None:
    """One name per thing: the palette lists the views and the open case's tools by their registered titles (with the
    same keys), and the Agents action; the welcome view's quick actions name the cases by their titles."""
    page = s.page
    s.open("thermal", "dark", "solve")
    s.key("/")
    page.wait_for_selector(".palette li", timeout=5000)
    items = page.evaluate("""() => [...document.querySelectorAll('.palette li')].map(li => ({ name: li.querySelector('b')?.textContent,
        key: li.querySelector('.kbd')?.textContent ?? null }))""")
    s.key("Escape")
    names = {i["name"]: i["key"] for i in items}
    s.checks["palette"] = {"entries": len(items), "runs": names.get("Runs"), "contingency": names.get("Contingency"),
                           "agents": "Agents" in names}
    # every registered view and every tool the open case offers, by its title with its key, and the shell's Network
    reg = s.registered()
    want = {"Network": "N", **{v["title"]: v["key"].upper() for v in reg["view_titles"].values()},
            **{t["title"]: t["key"].upper() for t in s.rail()}}
    for name, key in want.items():
        if names.get(name) != key:
            s.errors.append(f"palette: {name} should carry key {key}, got {names.get(name)!r}")
    if "Agents" not in names or "Hand this session to an agent" not in names:
        s.errors.append("palette lacks the Agents action or the hand-off")


SCOPF_THEMES = [("thermal", "dark"), ("transit", "light")]


def scopf(s: Smoke, tag: str, case_tag: str = "", bulk: bool = True, timeout_s: float = 120) -> None:
    """The OPF tool's security-constrained mode (open on the OPF tool): the default N-1 run, then (bulk) the 345 kV
    study with AS demand curves; click the top binding pair to draw its post-contingency flows."""
    page = s.page

    def done():
        page.wait_for_timeout(400)
        page.wait_for_function("""() => !document.querySelector('.panel [role=status]') &&
            !!document.querySelector('.panel .stats')""", timeout=timeout_s * 1000)
        s.idle(800)

    t0 = time.perf_counter()
    page.click(".panel [aria-label='OPF mode'] button:has-text('Security-constrained')")
    done()
    s.checks.setdefault(f"scopf{case_tag}_s", round(time.perf_counter() - t0, 1))
    stats = page.evaluate("() => [...document.querySelectorAll('.panel .stats .stat')].map(e => e.textContent)")
    s.checks.setdefault(f"scopf{case_tag}", {"stats": stats, "pairs": page.evaluate("() => document.querySelectorAll('.ctg-list .ctg').length")})
    if not any("✓" in x for x in stats):
        s.errors.append(f"SCOPF not certified: {case_tag or 'texas2k'} {stats}")
    s.shot(f"{tag}-scopf")
    if bulk:
        page.click(".panel [aria-label='Monitored voltage'] button:has-text('345')")
        page.click(".panel [aria-label='Ancillary services'] button:has-text('Demand curves')")
        page.click(".panel button:has-text('Run SCOPF')")
        done()
        s.checks.setdefault("scopf_asdc_mcpc", page.evaluate("() => document.querySelectorAll('.panel table[aria-label=\"Reserve prices\"] tbody tr').length"))
    page.click(".ctg-list .ctg:nth-child(1) .ctg-main")
    page.wait_for_timeout(2200)
    s.checks.setdefault(f"scopf{case_tag}_pair_view", page.evaluate("() => !!document.querySelector('.panel .scopf-view')"))
    s.shot(f"{tag}-scopf-pair")
    # back to the base-case mode for the next theme's OPF step
    page.click(".panel [aria-label='OPF mode'] button:has-text('Base case')")
    s.idle(1200)


def fcitc(s: Smoke, tag: str, case_tag: str = "", timeout_s: float = 120) -> None:
    """The Transfer tool's FCITC (open on the Transfer tool, PTDF computed): both directions with N-1, then the
    binding limiter's post-contingency flows."""
    page = s.page
    t0 = time.perf_counter()
    page.click(".panel button:has-text('Compute FCITC')")
    page.wait_for_selector(".panel .fcitc-dir", timeout=int(timeout_s * 1000))
    s.idle(600)
    s.checks.setdefault(f"fcitc{case_tag}_s", round(time.perf_counter() - t0, 1))
    s.checks.setdefault(f"fcitc{case_tag}", page.evaluate(
        "() => [...document.querySelectorAll('.panel .fcitc-dir .callout')].map(e => e.textContent)"))
    page.click(".panel .fcitc-dir li:nth-child(1) .ctg-main")
    page.wait_for_timeout(2000)
    s.checks.setdefault(f"fcitc{case_tag}_limiter_view", page.evaluate("() => !!document.querySelector('.panel .scopf-view')"))
    s.shot(f"{tag}-transfer-fcitc")
    page.click(".panel .fcitc-dir li:nth-child(1) .ctg-main")  # back to the solved flows


def hosting(s: Smoke, tag: str, case_tag: str = "", load_side: bool = False, timeout_s: float = 180) -> None:
    """The Hosting tool: the screen runs on open (a job), the heatmap draws; pick the best site for its limiter, and
    (load_side) switch to load hosting."""
    page = s.page
    t0 = time.perf_counter()
    s.key("x")
    page.wait_for_selector(".panel ul[aria-label='Best sites'] li", timeout=int(timeout_s * 1000))
    s.key("0")  # the whole case: earlier steps leave the camera on one limiter
    s.idle(1500)
    s.checks.setdefault(f"hosting{case_tag}_s", round(time.perf_counter() - t0, 1))
    s.checks.setdefault(f"hosting{case_tag}", {
        "stats": page.evaluate("() => [...document.querySelectorAll('.panel .stats .stat')].map(e => e.textContent)"),
        "foot": page.evaluate("() => document.querySelector('.panel .scopf-foot')?.textContent"),
        "contour_bands": s.contour_bands()})
    if not s.checks[f"hosting{case_tag}"]["contour_bands"]:
        s.errors.append(f"hosting heatmap empty: {case_tag or 'texas2k'}")
    s.shot(f"{tag}-hosting")
    page.click(".panel ul[aria-label='Best sites'] li:nth-child(1) .ctg-main")
    page.wait_for_selector(".panel .site-lim", timeout=30000)
    page.wait_for_timeout(1800)
    s.checks.setdefault(f"hosting{case_tag}_site", page.evaluate("() => document.querySelector('.panel .callout')?.textContent"))
    s.shot(f"{tag}-hosting-site")
    if load_side:
        page.click(".panel [aria-label='Hosting side'] button:has-text('Load')")
        page.wait_for_timeout(1500)
        s.shot(f"{tag}-hosting-load")
        page.click(".panel [aria-label='Hosting side'] button:has-text('Generation')")
    s.key("Escape")


def map_pushes(s: Smoke, key: str = "map_pushes") -> None:
    """On the open case (Solve tool, AC; Texas2k in the core, an extension's larger cases too): one edit
    pushes each branch's and station's feature state at most once (only those that changed), costs the contour
    nothing while it is off, and no two parallel circuits are drawn on top of each other (each offset takes the sign
    of the circuit's own direction). Records `checks[key]`."""
    page = s.page
    page.click(".panel .seg button:has-text('Off')")  # the contour
    s.idle(600)
    page.evaluate("""() => {
      const m = window.__gridMap
      window.__fs = { branches: 0, subs: 0 }; window.__contourSets = 0
      if (!m.__counted) {
        const f = m.setFeatureState.bind(m)
        // the loading tween sets `load` alone, frame by frame: only the state pushes count
        m.setFeatureState = (t, st) => { if (!('load' in st && Object.keys(st).length === 1)) window.__fs[t.source] = (window.__fs[t.source] ?? 0) + 1; return f(t, st) }
        const src = m.getSource('contour'), g = src.setData.bind(src)
        src.setData = (d) => { window.__contourSets++; return g(d) }
        m.__counted = true
      }
    }""")
    net = page.request.get(f"{URL}/api/sessions/{s.sid}/network").json()  # this page's own session
    s.key("d")  # one DC edit: the AC re-solve of 15k branches outlasts the click's wait, and pushes are the same
    s.idle(1500)
    s.key("o")
    s.idle(400)
    page.evaluate("() => { window.__fs = { branches: 0, subs: 0 }; window.__contourSets = 0 }")
    before = page.evaluate("() => document.querySelector('.summary').innerText")
    # the Outage panel's own edit (a click at a line's midpoint lands on a station on this dense map)
    page.click(".panel button:has-text('Open the most loaded branch')")
    page.wait_for_function("(b) => document.querySelector('.summary').innerText !== b", arg=before, timeout=30000)
    s.idle(1500)
    counts = page.evaluate("() => ({ ...window.__fs, contour: window.__contourSets })")
    # circuits between the same two stations (from the network), by the side of the line each is drawn on: its offset
    # times its drawn direction (map coordinates are tile-quantized, so stations metres apart cannot be told apart there)
    sub, br = net["buses"]["sub"], net["branches"]
    pair = {str(k): "-".join(map(str, sorted((sub[f], sub[t])))) for k, (f, t) in enumerate(zip(br["f"], br["t"])) if sub[f] != sub[t]}
    overlap = page.evaluate("""(pair) => {
      const seen = new Map(), groups = new Map()
      for (const f of window.__gridMap.querySourceFeatures('branches')) {
        const k = f.properties.k
        if (seen.has(k) || !f.properties.off || f.geometry.type !== 'LineString' || !(k in pair)) continue
        seen.set(k, 1)
        const c = f.geometry.coordinates, a = c[0], b = c[c.length - 1]
        const fwd = a[0] < b[0] || (a[0] === b[0] && a[1] < b[1])
        groups.set(pair[k], [...(groups.get(pair[k]) ?? []), f.properties.off * (fwd ? 1 : -1)])
      }
      let bad = 0
      for (const sides of groups.values()) if (new Set(sides).size < sides.length) bad++
      return { groups: groups.size, overlapping: bad }
    }""", pair)
    s.key("Meta+z")
    s.idle(500)
    nsubs = len(set(net["buses"]["sub"]))
    out = {**counts, "branches_total": len(net["branches"]["f"]), "subs_total": nsubs, "parallel": overlap}
    s.checks.setdefault(key, out)
    if counts["branches"] > out["branches_total"] or counts["subs"] > nsubs:
        s.errors.append(f"an edit pushed feature states more than once: {out}")
    if counts["contour"]:
        s.errors.append(f"an edit rebuilt the contour while it was off: {out}")
    if overlap["overlapping"]:
        s.errors.append(f"parallel circuits drawn on top of each other: {out}")
    s.key("s")
    s.key("a")  # back to AC for whatever the caller does next
    s.idle(1500)


IMPORT_THEMES = [("thermal", "dark"), ("transit", "light")]
AUX = DATA / "cases" / "texas2k" / "Texas2000_June2016.AUX"


def imports(s: Smoke, theme: str, mode: str) -> None:
    """Open case…: upload the Texas2k AUX through the modal's file input, read the import report, open the
    imported case (AC), run its Contingency and OPF panels, then delete the upload from the Solve panel's card."""
    page, tag = s.page, f"{theme}-{mode}"
    if not AUX.is_file():
        s.checks.setdefault("import_skipped", f"{AUX} not found")
        return
    s.open(theme, mode, "solve")
    page.click("button[aria-label='Open case…']")
    page.wait_for_selector(".open-case .drop", timeout=5000)
    s.checks.setdefault("import_notice", "127.0.0.1" in page.inner_text(".open-case .oc-notice"))
    page.set_input_files(".open-case input[type=file]", str(AUX))
    page.wait_for_selector(".open-case .oc-files li", timeout=5000)
    page.evaluate("() => document.querySelectorAll('.open-case .oc-uploads li').forEach(e => e.style.display = 'none')")
    s.shot(f"{tag}-open-case")
    page.click(".open-case button:has-text('Import')")
    page.wait_for_selector(".open-case .imp-report, .open-case .error-state", timeout=180000)
    if page.query_selector(".open-case .error-state"):
        s.errors.append(f"import failed: {page.inner_text('.open-case .error-state')}")
        return
    page.wait_for_timeout(400)
    s.checks.setdefault("import_report", page.evaluate("""() => ({
        format: [...document.querySelectorAll('.imp-report dl.kv dd')][0]?.textContent,
        counts: Object.fromEntries([...document.querySelectorAll('.imp-counts tbody tr')].map(r => [r.cells[0].textContent, r.cells[1].textContent])),
        notes: document.querySelectorAll('.imp-report .caveats li').length })"""))
    # the screenshot goes into git: never show other uploads on this machine (their titles may be confidential)
    page.evaluate("() => document.querySelectorAll('.open-case .oc-uploads li:not(:first-child)').forEach(e => e.style.display = 'none')")
    s.shot(f"{tag}-import-report")
    page.click(".open-case .oc-actions button:has-text('Open case')")
    page.wait_for_selector(".open-case", state="detached", timeout=5000)
    page.wait_for_function("() => document.querySelector('.case-pick select')?.value?.startsWith('upload-')", timeout=60000)
    case_id = page.evaluate("() => document.querySelector('.case-pick select').value")
    uid = case_id.removeprefix("upload-")
    try:
        page.wait_for_function("() => window.__gridMap && window.__gridMap.isStyleLoaded() && window.__gridMap.getSource('branches')", timeout=30000)
        s.idle(1200)
        s.checks.setdefault("import_picker", page.evaluate("() => [...document.querySelectorAll('.case-pick optgroup')].map(g => g.label)"))
        s.key("a")
        s.idle(1200)
        s.checks.setdefault("imported_summary", s.summary())
        s.checks.setdefault("imported_card", page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.imp-card dt')].map(dt =>
            [dt.textContent, dt.nextElementSibling.textContent]))"""))
        s.shot(f"{tag}-imported")
        s.key("c")
        s.checks.setdefault("imported_n1", s.n1(timeout_s=180))
        s.key("p")
        s.idle(1500)
        if not page.evaluate("() => !!document.querySelector('.panel .stats')"):
            page.click("button:has-text('Run OPF')")
            s.idle(1500)
        s.checks.setdefault("imported_opf", page.evaluate("""() => ({ stats: document.querySelectorAll('.panel .stats .stat').length,
            costs: [...document.querySelectorAll('.panel .seg[aria-label="Cost model"] button')].map(b => b.textContent),
            load_costs: !!document.querySelector('.panel input[type=file][accept=".csv,.m,.aux"]') })"""))
        # delete from the imported-model card, through its inline confirmation: the studio falls back to the default
        # case (with none, the welcome view and no case)
        default = next((c["id"] for c in page.request.get(f"{URL}/api/cases").json()["cases"] if c.get("default")), None)
        s.key("s")
        page.click(".panel button:has-text('Delete upload')")
        page.click(".panel .confirm button:has-text('Yes')")
        if default:
            page.wait_for_function("(d) => document.querySelector('.case-pick select')?.value === d", arg=default,
                                   timeout=60000)
        else:
            page.wait_for_selector(".welcome", timeout=60000)
        s.idle(800)
        left = [u["id"] for u in page.request.get(f"{URL}/api/uploads").json()["uploads"]]
        s.checks.setdefault("import_deleted", uid not in left)
        if uid in left:
            s.errors.append(f"upload {uid} still listed after Delete")
    finally:
        page.request.delete(f"{URL}/api/uploads/{uid}")  # never leave an upload behind (404 once deleted)


def tools(s: Smoke, theme: str, mode: str) -> None:
    """Every Network tool on Texas2k, for one theme × mode: Solve, Outage, Transfer (PTDF, FCITC), Hosting,
    Contingency (full AC N-1), OPF (and SCOPF in two themes), the Lab. Independent of every other theme: it opens
    fresh on `s.open` and touches no state outside its own page."""
    page = s.page
    tag = f"{theme}-{mode}"
    # Solve: AC on Texas2k
    s.open(theme, mode, "solve")
    summ = s.summary()
    s.checks.setdefault("summary_ac", summ)
    s.page.click("button:has-text('Voltage')")
    s.idle(900)
    s.checks.setdefault("contour_ms", page.evaluate("() => window.__contourMs"))
    s.shot(f"{tag}-solve")
    s.page.click(".seg button:has-text('Off')")
    # Outage: DC mode, click a 345 kV line. The < 1 s click guard is the default path's (each operation's
    # default engine: the kernel, docs/pypsa.md "The end state"); the same click with PyPSA forced has its own
    # bound. The session id is s.sid (this page's own, from its POST /api/sessions response - never the
    # server-wide "newest-used" list, which under sharding is often another shard's session); its defaults
    # come back after.
    defaults = {k: v for k, v in page.request.get(f"{URL}/api/sessions/{s.sid}/approximations").json()[
        "settings"].items() if k.startswith("engine_")}
    s.key("o")
    s.key("d")
    s.idle(500)
    hit = s.click_branch()
    hit["engine"] = defaults.get("engine_dc")
    s.checks.setdefault("outage", hit)
    s.page.click("button:has-text('Δ since last edit')")
    s.idle(900)
    s.shot(f"{tag}-outage")
    s.key("Meta+z")
    s.idle(300)
    page.request.put(f"{URL}/api/sessions/{s.sid}/approximations", data={"engine": "pypsa"})
    s.checks.setdefault("outage_pypsa", s.click_branch())
    s.key("Meta+z")
    s.idle(300)
    page.request.put(f"{URL}/api/sessions/{s.sid}/approximations", data=defaults)
    s.page.click(".panel .seg button:has-text('Loading')")
    s.key("Escape")
    # Transfer: default West → Coast area transfer
    s.key("t")
    s.key("0")
    s.page.wait_for_timeout(300)
    s.page.click("button:has-text('Compute PTDF')")
    s.idle(1200)
    s.checks.setdefault("ptdf_limit", page.evaluate("() => document.querySelector('.callout-v')?.textContent"))
    s.shot(f"{tag}-transfer")
    fcitc(s, tag)
    # Hosting: the heatmap of every 345 kV site's injection capability, a site's limiter
    hosting(s, tag, load_side=(theme, mode) in SCOPF_THEMES)
    # Contingency: full AC N-1 (background job); click the second ranked outage
    s.key("a")
    s.idle(400)
    s.key("c")
    s.checks.setdefault("n1_full", s.n1(timeout_s=120))
    n_items = page.evaluate("() => document.querySelectorAll('.ctg').length")
    s.page.click(".ctg:nth-child(2) .ctg-main")
    s.page.wait_for_timeout(1600)
    s.checks.setdefault("n1_items", n_items)
    s.checks.setdefault("n1_post_view", page.evaluate("() => !!document.querySelector('.ro-note')"))
    s.shot(f"{tag}-contingency")
    # OPF: windy scenario, run, LMP contour + binding constraints
    s.key("Escape")
    s.key("p")
    s.key("0")
    s.page.wait_for_timeout(300)
    s.page.evaluate("""() => { const r = document.querySelector('.panel input[type=range]'); if (r) { r.value = '0.8'; r.dispatchEvent(new Event('change', { bubbles: true })) } }""")
    s.idle(1500)
    if not page.evaluate("() => !!document.querySelector('.stats')"):
        s.page.click("button:has-text('Run OPF')")
        s.idle(1500)
    s.checks.setdefault("opf_binding", page.evaluate("() => document.querySelectorAll('.panel .list .item').length"))
    s.shot(f"{tag}-opf")
    if (theme, mode) in SCOPF_THEMES:
        scopf(s, tag)
    # Lab
    s.key("l")
    s.page.wait_for_timeout(700)
    s.shot(f"{tag}-lab")


def timeseries_inputs(s: Smoke, theme: str, mode: str) -> None:
    """The Time series tool's Inputs row: the bundled Sample day, then the same day as a file through File…, each
    certified for all 24 hours and named in the run's footer."""
    page = s.page
    s.open(theme, mode, "timeseries", case="texas2k", solve="dc")
    seg = "[role=radiogroup][aria-label='Inputs']"
    page.wait_for_selector(f"{seg} [data-id='sample']", timeout=30000)
    page.click(f"{seg} [data-id='sample']")
    page.wait_for_function("() => document.querySelector('.ts-date input')?.value === '2026-10-10'", timeout=10000)

    def run_and_read() -> dict:
        # the footer names no run, so two runs of one file read alike: wait for a footer this run drew
        page.evaluate("() => document.querySelector('.ts-foot')?.setAttribute('data-old', '')")
        page.click(".panel button:has-text('Run the day')")
        page.wait_for_function("""() => document.querySelector('.ts-foot:not([data-old])')?.textContent
            ?.includes('inputs file texas2k-day.csv')""", timeout=120000)
        s.idle(800)
        return {"certified": page.evaluate("""() => [...document.querySelectorAll('.panel .stats')[0].querySelectorAll('.stat')]
            .find(e => e.querySelector('.stat-l')?.textContent === 'Certified')?.querySelector('.stat-v')?.textContent"""),
            "foot": page.evaluate("() => document.querySelector('.ts-foot').textContent")}

    sample = run_and_read()
    page.set_input_files("input[aria-label='Inputs file']", str(ROOT / "examples" / "timeseries" / "texas2k-day.csv"))
    page.wait_for_function("() => document.querySelector(\"[aria-label='Inputs'] [data-id='file']\")?.getAttribute('aria-checked') === 'true'",
                           timeout=30000)
    upload = run_and_read()  # a run of its own, named as it was uploaded, not as it is stored
    s.checks.setdefault("timeseries_inputs", {"sample": sample, "file": upload})
    for name, got in (("Sample day", sample), ("File…", upload)):
        if (got["certified"] or "").replace(" ", "") != "24/24":
            s.errors.append(f"time series on {name} not certified every hour: {got}")


def overviews_block(s: Smoke, skip: bool) -> None:
    """A final overview screenshot of every theme × mode, plus IEEE 118 once. `skip` covers `--quick`, which the
    full run's overviews skip."""
    if skip:
        return
    for theme, mode in ALL:
        s.open(theme, mode, "solve")
        s.key("[")
        s.page.wait_for_timeout(1200)
        s.shot(f"overview-{theme}-{mode}")
    s.open("thermal", "dark", "solve", case="ieee118")
    s.shot("ieee118-thermal-dark")


# ---- the segment registry (CHATLMP_E2E_EXT) --------------------------------------------------------------------------
# The run is a list of steps, each in a segment (the unit `run_sharded.sh` gives one shard's fresh browser). The core
# registers its own below; an extension (a plug-in package's smoke steps: docs/testing.md "Smoke segments") registers
# more through `CHATLMP_E2E_EXT`, and may add steps to a core segment. One name, one owner: a segment or step that two
# owners register stops the run naming both, as the UI's extensions do (docs/extending.md "UI extensions").

E2E_EXT = "CHATLMP_E2E_EXT"  # the extensions to load, in order; unset or empty, none (the core alone)
EXT_MODULE = "smoke_ext.py"  # what an extension directory holds
# the core's single-run flags (`--build` …), each selecting the steps that list it; an extension adds its own with
# `Registry.mode`. With several given, the first in this order (then the extensions') wins.
MODES = ("build", "timeseries", "imports", "races", "runs", "pages")
OTHER_FLAGS = ("quick", "refresh-docs", "shard", "merge", "plan", "workers")  # never a mode's name

Gate = Callable[[Smoke], "str | None"]  # why a step cannot run on this server (its data or UI is absent), or None
Check = Callable[..., None]  # check(get_ok, msg, detail=None), as `check_full` passes it


class SegmentConflict(Exception):
    """Two owners registered one segment or step name (or an extension could not be loaded)."""


@dataclass(frozen=True)
class Segment:
    name: str
    weight: int  # rough relative cost, for `plan_shards`' load balancing (not a measured wall time)
    workers: int | str  # the worker pool its shard needs beyond the floor of 1: "rest" (the spare budget) or a count
    owner: str


@dataclass(frozen=True)
class Step:
    name: str
    segment: str
    order: float  # its place in the full run, among every owner's steps
    run: Callable[[Smoke, bool], None]  # (s, quick)
    modes: frozenset[str]  # the single-run flags that run it (MODES); a full or quick run runs every step
    quick: bool  # whether `--quick` runs it
    gate: Gate | None
    checks: Callable[[dict, Check], None] | None  # the value assertions on its checks (`check_full`)
    owner: str


@dataclass(frozen=True)
class ViewportRow:
    order: float
    case: str | None
    tool: str | None
    view: str | None
    gate: Gate | None
    owner: str


class Registry:
    """Segments, their steps, and the rows a core step reads from extensions (the viewport's cases and pages, the
    welcome view's sections before Start here)."""

    def __init__(self) -> None:
        self.segments: dict[str, Segment] = {}
        self.steps: dict[str, Step] = {}
        self.modes: dict[str, str] = dict.fromkeys(MODES, "core")  # single-run flag -> its owner, in flag order
        self.viewport_rows: list[ViewportRow] = []
        self.welcome_sections: list[tuple[float, str, Gate | None]] = []
        self.extensions: list[dict[str, str]] = []
        self.owner = "core"

    def _claim(self, table: dict, kind: str, name: str) -> None:
        if name in table:
            was = table[name].owner
            raise SegmentConflict(f'{kind} "{name}" is registered twice by {was}' if was == self.owner
                                  else f'{kind} "{name}" is registered by both {was} and {self.owner}')

    def segment(self, name: str, weight: int, *, workers: int | str = 0) -> None:
        if not (isinstance(workers, int) and workers >= 0) and workers != "rest":
            raise SegmentConflict(f'segment "{name}" ({self.owner}): workers must be "rest" or a count, got {workers!r}')
        self._claim(self.segments, "segment", name)
        self.segments[name] = Segment(name, weight, workers, self.owner)

    def mode(self, name: str) -> None:
        """A single-run flag of the registering extension's own (`--<name>`), for its steps to list in `modes`."""
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name in OTHER_FLAGS:
            raise SegmentConflict(f'mode "{name}" ({self.owner}): a mode is a lowercase word, not one of {OTHER_FLAGS}')
        if name in self.modes:
            was = self.modes[name]
            raise SegmentConflict(f'mode "{name}" is registered twice by {was}' if was == self.owner
                                  else f'mode "{name}" is registered by both {was} and {self.owner}')
        self.modes[name] = self.owner

    def step(self, name: str, run: Callable[[Smoke, bool], None], *, segment: str, order: float,
             modes: tuple[str, ...] = (), quick: bool = True, gate: Gate | None = None,
             checks: Callable[[dict, Check], None] | None = None) -> None:
        if segment not in self.segments:
            raise SegmentConflict(f'step "{name}" ({self.owner}) joins segment "{segment}", which nothing registered')
        if unknown := set(modes) - set(self.modes):
            raise SegmentConflict(f'step "{name}" ({self.owner}) lists unknown modes {sorted(unknown)} '
                                  "(an extension registers its own first: Registry.mode)")
        self._claim(self.steps, "step", name)
        self.steps[name] = Step(name, segment, order, run, frozenset(modes), quick, gate, checks, self.owner)

    def viewport(self, order: float, *, case: str | None = None, tool: str | None = None, view: str | None = None,
                 gate: Gate | None = None) -> None:
        self.viewport_rows.append(ViewportRow(order, case, tool, view, gate, self.owner))

    def welcome_section(self, order: float, title: str, gate: Gate | None = None) -> None:
        self.welcome_sections.append((order, title, gate))

    def ordered(self) -> list[Step]:
        return sorted(self.steps.values(), key=lambda t: (t.order, t.name))

    def segment_order(self) -> list[str]:
        """Segment names in the order of their first step (the single run's order); a segment with no step is left out."""
        out: list[str] = []
        for t in self.ordered():
            if t.segment not in out:
                out.append(t.segment)
        return out

    def steps_of(self, segment: str) -> list[Step]:
        return [t for t in self.ordered() if t.segment == segment]


def ext_sources(value: str | None) -> list[Path]:
    """The extensions `CHATLMP_E2E_EXT` names (os.pathsep-separated, in order; a path listed twice loads once): unset
    or empty, none (the core alone). Each is a directory holding `smoke_ext.py`, or a `.py` file; a relative path
    resolves against the working directory."""
    out: list[Path] = []
    for part in (value or "").split(os.pathsep):
        if part.strip() and (p := Path(part.strip()).expanduser().resolve()) not in out:
            out.append(p)
    return out


def _load_ext(reg: Registry, src: Path, index: int) -> None:
    import importlib.util

    path = src / EXT_MODULE if src.is_dir() else src
    if not path.is_file():
        raise SegmentConflict(f"{E2E_EXT} names {src}, which holds no {EXT_MODULE}")
    sys.modules.setdefault("smoke", sys.modules[__name__])  # its `import smoke` is the harness loading it, not a copy
    spec = importlib.util.spec_from_file_location(f"_chatlmp_e2e_ext_{index}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    name = getattr(mod, "NAME", None) or (src.name if src.is_dir() else src.stem)
    if any(e["name"] == name for e in reg.extensions):
        raise SegmentConflict(f'two smoke extensions are named "{name}" ({path} and an earlier one)')
    if not callable(getattr(mod, "register", None)):
        raise SegmentConflict(f"smoke extension {name} ({path}) has no register(registry) function")
    reg.owner = name
    try:
        mod.register(reg)
    finally:
        reg.owner = "core"
    reg.extensions.append({"name": name, "path": str(path)})


def build_registry(sources: list[Path] | None = None) -> Registry:
    """The core's segments and steps, then each extension's, in order (`sources`; default: `ext_sources` of the
    environment)."""
    reg = Registry()
    register_core(reg)
    for i, src in enumerate(ext_sources(os.environ.get(E2E_EXT)) if sources is None else sources):
        _load_ext(reg, src, i)
    return reg


_REGISTRY: Registry | None = None


def registry() -> Registry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = build_registry()
    return _REGISTRY


# gates the core's steps and an extension's share
def case_built(s: Smoke, case: str) -> bool:
    return any(c["id"] == case and c["available"] for c in s.page.request.get(f"{URL}/api/cases").json()["cases"])


def needs_case(case: str, tool: str | None = None) -> Gate:
    """A gate: the server has `case` built and (with `tool`) the UI under test registered that tool."""
    def gate(s: Smoke) -> str | None:
        if tool and not s.has_tool(tool):
            return f"the UI has no {tool} tool"
        return None if case_built(s, case) else f"case {case} is not built"
    return gate


def _sample_day(s: Smoke) -> str | None:
    """A gate: the Time series tool is here, and so are Texas2k and the bundled day that drives it."""
    why = needs_case("texas2k", "timeseries")(s)
    if why:
        return why
    return None if s.page.request.get(f"{URL}/api/timeseries/inputs").json().get("sample") else "the bundled sample day is missing"


def _check_timeseries_inputs(c: dict, check: Check) -> None:
    check(lambda: all(c["timeseries_inputs"][k]["certified"].replace(" ", "") == "24/24" for k in ("sample", "file")),
          f"time series inputs row: {c.get('timeseries_inputs')}")


def _check_tools(c: dict, check: Check) -> None:
    # The threshold is real (never scaled by GS_E2E_WAIT_SCALE - see click_branch); the detail carries the
    # actual ms and the load at measurement time, so a slow number is visible, never a bare pass/fail.
    check(lambda: c["outage"]["round_trip_ms"] < 1000, "outage round_trip_ms >= 1000",  # the default path (the kernel)
          lambda: f"outage round_trip_ms {c['outage']['round_trip_ms']:.0f} >= 1000 (load {c['outage'].get('load_1m', '?')})")
    check(lambda: c["outage_pypsa"]["round_trip_ms"] < 3000, "outage_pypsa round_trip_ms >= 3000",  # PyPSA forced
          lambda: f"outage_pypsa round_trip_ms {c['outage_pypsa']['round_trip_ms']:.0f} >= 3000 (load {c['outage_pypsa'].get('load_1m', '?')})")
    check(lambda: c["n1_items"] > 10 and c["n1_post_view"], "n1_items <= 10 or n1_post_view falsy")
    check(lambda: c["opf_binding"] > 0, "opf_binding <= 0")
    check(lambda: bool(c["ptdf_limit"]), "ptdf_limit falsy")
    check(lambda: bool(c["fcitc"]) and c["fcitc_limiter_view"], "fcitc or fcitc_limiter_view falsy")
    check(lambda: c["hosting"]["contour_bands"] > 0 and bool(c["hosting_site"]), "hosting contour_bands/hosting_site")


def _check_imports(c: dict, check: Check) -> None:
    if "import_report" in c:
        check(lambda: c["import_notice"] and c["import_report"]["counts"]["buses"] == "2,007", "import_report buses")
        check(lambda: c["import_picker"] == ["Built-in", "Uploaded"] and c["import_deleted"], "import_picker/import_deleted")
        check(lambda: c["imported_n1"]["pending"] == 0 and c["imported_opf"]["load_costs"], "imported_n1/imported_opf")


def _check_runs(c: dict, check: Check) -> None:
    # the Runs page (U1): the agent's sweep and tune and the hand-off snapshot, filtered, opened on the map
    check(lambda: {"sweep", "tune", "snapshot"} <= set(c["runs_page"]["kinds"]) and set(c["runs_page"]["filtered"]) == {"sweep"},
          "runs_page kinds/filtered")
    check(lambda: c["runs_page"]["metrics"] > 0 and c["runs_page"]["scenarios"] > 1 and bool(c["runs_key"]),
          "runs_page metrics/scenarios/runs_key")
    check(lambda: c["runs_open"]["undo"].startswith("Undo:") and c["runs_open"]["case"] == "texas2k", "runs_open")
    # a failed poll is shown and recovered from, the empty index has its two commands, all text at 4.5:1 (U6), and
    # the e2e's own runs are removed afterwards
    check(lambda: c["runs_resilience"]["table_kept"] and c["runs_resilience"]["recovered_s"] < 20
          and len(c["runs_resilience"]["empty"]["commands"]) == 2, "runs_resilience")
    check(lambda: all(v >= 4.5 for v in c["runs_contrast"].values()) and len(c["runs_contrast"]) >= 1, "runs_contrast")
    check(lambda: len(c["runs_cleanup"]["runs"]) == 2, "runs_cleanup")


def _check_tool_states(c: dict, check: Check) -> None:
    check(lambda: all(t["status"] for t in c["tool_states"].values()), "tool_states status")
    check(lambda: all(len(t["empty"]) == 1 for t in c["tool_states"].values() if t["expects_empty"]), "tool_states empty")


def _check_edit_list(c: dict, check: Check) -> None:
    # the inspector's edits and the edit list, dark and light (edit_list appends an error when one is wrong)
    check(lambda: all(f"edit_list_{t}-{m}" in c for t, m in EDIT_THEMES), "edit_list not run in every EDIT_THEMES combo")
    check(lambda: len(c["edit_contrast"]) == len(ALL) and not any(v["low"] for v in c["edit_contrast"].values()),
          "edit_contrast below WCAG AA or not run in every theme")


def _check_build(c: dict, check: Check) -> None:
    # the Build tool, dark and light: every interaction, undone back to the case (build appends an error when one is wrong)
    check(lambda: all(f"build_{t}-{m}" in c for t, m in EDIT_THEMES), "build not run in every EDIT_THEMES combo")
    check(lambda: len(c[f"build_{EDIT_THEMES[0][0]}-{EDIT_THEMES[0][1]}"]["contrast"]) == len(ALL), "build contrast not run in every theme")


def _check_ui(c: dict, check: Check) -> None:
    # panels and dialogs: wind slider, Bus mode, Open case under an upload, names, deep links
    check(lambda: c["ui_checks"]["tab_outside"] == 0 and c["ui_checks"]["focus_back"] == "Open case…"
          and c["ui_checks"]["lab_unnamed"] == 0 and c["ui_checks"]["solve_AC"], "ui_checks tab/focus/lab/solve_AC")
    check(lambda: c["ui_checks"]["esc_while_sending"] == {"open": True, "focus_inside": True}
          and c["ui_checks"]["bus_mode"] == "Bus", "ui_checks esc/bus_mode")
    check(lambda: "[object Object]" not in c["ui_checks"]["detail"]
          and bool(c["ui_checks"]["wind"]["solve"])
          and _pct(c["ui_checks"]["wind"]["solve"]) == _pct(c["ui_checks"]["wind"]["opf"]),
          "ui_checks detail/wind")  # Solve's slider reads "N% of nameplate", OPF's "N%" - same value, by design


def _map_pushes_texas2k(s: Smoke, quick: bool) -> None:
    s.open("thermal", "dark", "solve", solve="ac")
    s.idle(800)
    map_pushes(s)


def register_core(reg: Registry) -> None:
    """The public core's segments: the shell and its interface checks, every tool on Texas2k in each theme, the edit
    list, the Build tool, the map's feature-state pushes, Open case… and the overviews."""
    reg.segment("shell_pages", 2)
    for order, name, fn, modes, chk in [
        (10, "shell", lambda s, q: shell(s), ("runs", "pages"),
         lambda c, check: check(lambda: "Runs" in c["welcome"]["quick"] and "Agents" in c["welcome"]["quick"],
                                "welcome quick actions")),
        (30, "runs_page", lambda s, q: runs_page(s, RUNS_THEMES[:1] if q else RUNS_THEMES), ("runs", "pages"), _check_runs),
        (40, "palette_and_welcome", lambda s, q: palette_and_welcome(s), ("runs", "pages"),
         lambda c, check: check(lambda: c["palette"]["runs"] == "R" and c["palette"]["contingency"] == "C"
                                and bool(c["palette"]["agents"]), "palette runs/contingency/agents")),
        (50, "tool_states", lambda s, q: tool_states(s), ("runs", "pages"), _check_tool_states),
        (60, "inspector_extension", lambda s, q: inspector_extension(s), ("runs", "pages"),
         lambda c, check: check(lambda: c["inspector_extension"]["value"] == f"branch {c['inspector_extension']['branch']}",
                                "inspector_extension")),
        (70, "viewport", lambda s, q: viewport(s), ("runs", "pages"),
         lambda c, check: check(lambda: bool(c["viewport"]) and not any(v["bad"] for v in c["viewport"].values()), "viewport")),
        # late and out-of-order replies (a solve after a case switch, two switches) land nowhere wrong
        (80, "reply_order", lambda s, q: reply_order(s), ("races", "pages"),
         lambda c, check: check(lambda: c["reply_order"]["solve_after_switch"]["kept"]
                                and c["reply_order"]["two_switches"] == {"case": "texas2k", "url": "texas2k"}, "reply_order")),
        # a session the server closed: its card, then Reopen with the edit in the undo history
        (90, "lost_session", lambda s, q: lost_session(s), ("races", "pages"),
         lambda c, check: check(lambda: c["lost_session"].get("card")
                                and c["lost_session"]["undo_after"] == c["lost_session"]["undo_before"], "lost_session")),
        (100, "ui_checks", lambda s, q: ui_checks(s), ("races", "pages"), _check_ui),
    ]:
        reg.step(name, fn, segment="shell_pages", order=order, modes=modes, checks=chk)
    for i, (theme, mode) in enumerate(TOOL_THEMES):  # the heaviest group, so the one split finest
        name = f"tools:{theme}-{mode}"
        reg.segment(name, 3)
        reg.step(name, lambda s, q, theme=theme, mode=mode: tools(s, theme, mode), segment=name, order=200 + i,
                 quick=i == 0, checks=_check_tools if i == 0 else None)
    reg.segment("edit_list", 1)
    reg.step("edit_list", lambda s, q: ([edit_list(s, theme, mode) for theme, mode in EDIT_THEMES], edit_contrast(s)),
             segment="edit_list", order=300, checks=_check_edit_list)
    reg.segment("build", 1)
    reg.step("build", lambda s, q: [build(s, theme, mode, contrast=i == 0) for i, (theme, mode) in enumerate(EDIT_THEMES)],
             segment="build", order=310, modes=("build",), checks=_check_build)
    reg.segment("map_pushes", 1)
    reg.step("map_pushes", _map_pushes_texas2k, segment="map_pushes", order=320,
             checks=lambda c, check: check(lambda: c["map_pushes"]["branches_total"] > 0, "map_pushes not run"))
    reg.segment("timeseries_inputs", 1)  # after an extension's Time series runs (430) in a single run
    reg.step("timeseries_inputs", lambda s, q: timeseries_inputs(s, *TOOL_THEMES[0]), segment="timeseries_inputs", order=440,
             modes=("timeseries",), quick=False, gate=_sample_day, checks=_check_timeseries_inputs)
    reg.segment("imports", 4)
    reg.step("imports", lambda s, q: [imports(s, theme, mode) for theme, mode in (IMPORT_THEMES[:1] if q else IMPORT_THEMES)],
             segment="imports", order=500, modes=("imports",), checks=_check_imports)
    reg.segment("overviews", 1)
    reg.step("overviews", lambda s, q: overviews_block(s, skip=q), segment="overviews", order=600, quick=False)
    reg.viewport(10, case="texas2k", tool="solve")
    reg.viewport(100, view="runs")


# ---- running it ------------------------------------------------------------------------------------------------------
def _browser(p):
    return p.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"])


def _run_step(s: Smoke, step: Step, quick: bool, skipped: dict[str, str]) -> None:
    """Run `step` unless its gate says this server cannot (recorded in `skipped`, never an error)."""
    why = step.gate(s) if step.gate else None
    if why:
        skipped[step.name] = why
        return
    step.run(s, quick)


def select(reg: Registry, quick: bool = False, mode: str | None = None) -> list[Step]:
    """The steps a single run takes: every one (`--quick`: those marked quick), or those listing `mode`."""
    if mode is not None and mode not in reg.modes:
        raise SystemExit(f"unknown mode {mode!r}: one of {', '.join(reg.modes)}")
    return [t for t in reg.ordered() if (mode in t.modes if mode else (t.quick or not quick))]


def run(quick: bool = False, mode: str | None = None) -> dict:
    guard = Guard(URL)  # refuses servers not on a sandbox before anything runs (tests/e2e/sandbox.py)
    reg = registry()
    skipped: dict[str, str] = {}
    with sync_playwright() as p, guard:  # a run that raises still names what it wrote outside the sandbox
        browser = _browser(p)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        s = Smoke(page)
        for step in select(reg, quick, mode):
            _run_step(s, step, quick, skipped)
        browser.close()
    res = {"checks": s.checks, "errors": s.errors, "external_requests": s.external, "bad_responses": s.bad_responses,
           "console": {"app": s.console, "gpu_notices": s.gpu_notices, "provoked": s.provoked},
           "skipped": skipped, "extensions": [e["name"] for e in reg.extensions]}
    res["shared_data_written"] = guard.leaks()
    s.errors += [f"wrote outside the sandbox: {p}" for p in res["shared_data_written"][:50]]
    _save("smoke.json", res)
    return res


def _save(name: str, res: dict) -> None:
    """Write a result into OUT, which a fresh checkout lacks until a screenshot makes it (a run whose steps were all
    skipped takes none)."""
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(res, indent=2, default=str))


def check_full(out: dict, reg: Registry | None = None) -> list[str]:
    """The value assertions on a full (`quick=False`) run's checks, as a list of failure descriptions (empty == all
    good) instead of raw asserts, so the pytest wrapper and `--merge`'s exit status apply exactly the same checks to
    the single-process and the sharded result. Each registered step brings its own; a step its gate skipped
    (`out["skipped"]`: its data or UI is absent) has none applied, and one an extension owns applies only while that
    extension is loaded. A step that crashed or never ran is still checked, so its missing keys are reported."""
    reg = reg or registry()
    c = out["checks"]
    skipped = out.get("skipped", {})
    problems: list[str] = []

    def check(get_ok: Callable[[], bool], msg: str, detail: Callable[[], str] | None = None) -> None:
        try:
            ok = get_ok()
        except Exception as exc:  # a missing/malformed key fails the check, not the merge
            problems.append(f"{msg}: {exc!r}")
            return
        if not ok:
            try:
                problems.append(detail() if detail else msg)
            except Exception:  # the detail itself couldn't be built - still report the plain failure
                problems.append(msg)

    check(lambda: not out["console"]["app"], "console.app not empty")  # U3: no error or warning from the app
    for step in reg.ordered():
        if step.checks and step.name not in skipped:
            step.checks(c, check)
    return problems


def plan_shards(of: int, reg: Registry | None = None) -> list[list[str]]:
    """Assign the registry's segments to `of` shards by greedy longest-processing-time-first bin packing on their
    rough weight: sort heaviest first (ties in the run's order), always add the next segment to the currently lightest
    shard. Keeps a single heavy segment from sharing a shard with another heavy one by the coincidence of
    `index % of`, which plain round-robin does for some `of`."""
    reg = reg or registry()
    bins: list[list[str]] = [[] for _ in range(of)]
    totals = [0] * of
    for name in sorted(reg.segment_order(), key=lambda n: -reg.segments[n].weight):  # stable: ties keep run order
        i = min(range(of), key=lambda i: totals[i])
        bins[i].append(name)
        totals[i] += reg.segments[name].weight
    return bins


def worker_split(of: int, total: int, reg: Registry | None = None) -> list[int]:
    """Each shard's worker pool (`CHATLMP_WORKERS`) out of `total`: a floor of 1 each; a shard holding a segment that
    reserves a count gets it on top when more than that is spare (taken out of the rest, never added to the total);
    the spare that is left goes to the shard(s) holding a segment that asks for "rest" (the heaviest pool user, such as
    full AC N-1 over a large case), shared evenly between them."""
    reg = reg or registry()
    bins = plan_shards(of, reg)
    claims: list[int | str] = []
    for names in bins:
        ws = [reg.segments[n].workers for n in names]
        claims.append("rest" if "rest" in ws else sum(ws))
    out = [1] * of
    spare = max(total - of, 0)
    for i, claim in enumerate(claims):
        if claim != "rest" and claim and spare > claim:
            out[i] += claim
            spare -= claim
    rest = [i for i, claim in enumerate(claims) if claim == "rest"]
    for j, i in enumerate(rest):
        out[i] += spare // len(rest) + (1 if j < spare % len(rest) else 0)
    return out


def run_sharded(shard: int, of: int) -> dict:
    """Run this shard's slice of the registry's segments (`plan_shards(of)[shard - 1]`), each against its own
    fresh browser, on the dev server `scripts/dev` already started for *this shard* (its own ports and data
    dirs - `run_sharded.sh` gives every shard its own server, never one shared between them). Writes
    `smoke.shard{shard}of{of}.json` keyed *per segment* (not flattened), so `merge_shards` can recombine every
    shard's segments in the run's canonical order and reproduce the single run's first-theme-wins `setdefault`
    semantics regardless of which shard ran which segment. A segment that raises is recorded as a
    `[name] crashed: ...` error and skipped (it reports a flake instead of losing every other segment already run
    in this shard). Every response with status >= 400 from this shard's own server is recorded in `bad_responses`
    ("<status> <url>") - diagnostic only, never added to `errors`. `console`/`gpu_notices`/`provoked` accumulate
    across every segment the same way `errors` does. Opens its own `Guard(URL)` first, exactly like `run()`, so a
    shard refuses to drive a server that is not on its own sandbox and reports whatever it wrote outside it as
    `shared_data_written`, folded into `errors`. Asserts nothing itself beyond harness errors: `--merge` applies
    `check_full` to the merged result, same as the single run's pytest wrapper."""
    if of < 1 or not (1 <= shard <= of):
        raise SystemExit(f"--shard k/n needs 1 <= k <= n, got {shard}/{of}")
    guard = Guard(URL)  # refuses this shard's server if it is not on its own sandbox (tests/e2e/sandbox.py)
    reg = registry()
    mine = plan_shards(of, reg)[shard - 1]
    segment_checks: dict[str, dict] = {}
    segment_seconds: dict[str, float] = {}
    skipped: dict[str, str] = {}
    errors: list[str] = []
    external: list[str] = []
    bad_responses: list[str] = []
    console: list[dict] = []
    gpu_notices = 0
    provoked: list[str] = []
    with sync_playwright() as p, guard:  # a run that raises still names what it wrote outside the sandbox
        for name in mine:
            browser = _browser(p)
            page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
            s = Smoke(page)
            t0 = time.monotonic()
            try:
                for step in reg.steps_of(name):
                    _run_step(s, step, False, skipped)
            except Exception as exc:
                errors.append(f"[{name}] crashed: {exc!r}")
            finally:
                browser.close()
            segment_seconds[name] = round(time.monotonic() - t0, 1)
            segment_checks[name] = s.checks
            errors.extend(f"[{name}] {e}" for e in s.errors)
            external.extend(s.external)
            bad_responses.extend(f"[{name}] {r}" for r in s.bad_responses)
            console.extend(s.console)
            gpu_notices += s.gpu_notices
            provoked.extend(s.provoked)
    leaked = guard.leaks()
    errors += [f"wrote outside the sandbox: {p}" for p in leaked[:50]]
    res = {
        "segment_checks": segment_checks,
        "segment_seconds": segment_seconds,
        "skipped": skipped,
        "errors": errors,
        "external_requests": external,
        "bad_responses": bad_responses,
        "console": console,
        "gpu_notices": gpu_notices,
        "provoked": provoked,
        "segments": mine,
        "extensions": [e["name"] for e in reg.extensions],
        "shared_data_written": leaked,
    }
    _save(f"smoke.shard{shard}of{of}.json", res)
    return res


def merge_shards(of: int) -> dict:
    """Merge `smoke.shard{1..of}of{of}.json` (written by `run_sharded`) into the same `smoke.json` shape the
    single run produces. Checks are combined per segment, in the run's order, with `setdefault`: that is the
    single-browser run's own order, so a key shared by several themes resolves to the same theme's value as the
    single run, not to whichever shard happened to finish last. Errors and external requests are concatenated; a
    missing shard file, a crashed segment or a shard that loaded other smoke extensions shows up as a reported
    error, not a silently-skipped check (`check_full` below still runs against whatever checks did arrive)."""
    if of < 1:
        raise SystemExit(f"--merge n needs n >= 1, got {of}")
    reg = registry()
    order = reg.segment_order()
    exts = [e["name"] for e in reg.extensions]
    all_segment_checks: dict[str, dict] = {}
    skipped: dict[str, str] = {}
    errors: list[str] = []
    external: list[str] = []
    bad_responses: list[str] = []
    console: list[dict] = []
    gpu_notices = 0
    provoked: list[str] = []
    shared_data_written: list[str] = []
    seen = 0
    for shard in range(1, of + 1):
        f = OUT / f"smoke.shard{shard}of{of}.json"
        if not f.is_file():
            continue
        seen += 1
        data = json.loads(f.read_text())
        if data.get("extensions", []) != exts:
            errors.append(f"shard {shard} ran with smoke extensions {data.get('extensions')}, the merge with {exts}")
        all_segment_checks.update(data["segment_checks"])
        skipped.update(data.get("skipped", {}))
        errors += data["errors"]
        external += data["external_requests"]
        bad_responses += data.get("bad_responses", [])
        console += data.get("console", [])
        gpu_notices += data.get("gpu_notices", 0)
        provoked += data.get("provoked", [])
        shared_data_written += data.get("shared_data_written", [])
        f.unlink()
    if seen != of:
        errors.append(f"only {seen}/{of} shard result files were found to merge")
    missing = [name for name in order if name not in all_segment_checks]
    if missing:
        errors.append(f"segments missing from every shard result (crashed or shard file missing): {missing}")
    checks: dict[str, object] = {}
    for name in order:
        for k, v in all_segment_checks.get(name, {}).items():
            checks.setdefault(k, v)
    console_summary = {"app": console, "gpu_notices": gpu_notices, "provoked": provoked}
    errors.extend(check_full({"checks": checks, "console": console_summary, "skipped": skipped}, reg))
    res = {"checks": checks, "errors": errors, "external_requests": external, "bad_responses": bad_responses,
           "console": console_summary, "skipped": skipped, "extensions": exts,
           "shared_data_written": shared_data_written}
    _save("smoke.json", res)
    return res


def _arg(argv: list[str], flag: str) -> str | None:
    value = None
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            value = argv[i + 1]
        elif a.startswith(flag + "="):
            value = a.split("=", 1)[1]
    return value


def _shard_arg(argv: list[str]) -> tuple[int, int] | None:
    value = _arg(argv, "--shard")
    if value is None:
        return None
    try:
        k, n = value.split("/")
        return int(k), int(n)
    except ValueError:
        raise SystemExit(f"--shard needs k/n (e.g. --shard 2/3), got {value!r}") from None


def _int_arg(argv: list[str], flag: str) -> int | None:
    value = _arg(argv, flag)
    try:
        return None if value is None else int(value)
    except ValueError:
        raise SystemExit(f"{flag} needs a whole number, got {value!r}") from None


def main(argv: list[str]) -> int:
    try:
        reg = registry()
    except SegmentConflict as e:
        print(f"smoke: {e}", file=sys.stderr)
        return 2
    # a flag nothing here knows (an extension's mode while that extension is not loaded, say) stops the run, rather
    # than running everything
    unknown = [a for a in argv[1:] if a.startswith("--") and a[2:].split("=", 1)[0] not in (*reg.modes, *OTHER_FLAGS)]
    if unknown:
        print(f"smoke: unknown flag(s) {' '.join(unknown)}: the modes here are "
              f"{', '.join('--' + m for m in reg.modes)} (an extension's own modes need its directory in {E2E_EXT})",
              file=sys.stderr)
        return 2
    shard = _shard_arg(argv)
    merge = _int_arg(argv, "--merge")
    plan = _int_arg(argv, "--plan")
    if shard is not None and "--quick" in argv:
        raise SystemExit("--quick has no effect with --shard: shards always run the full (quick=False) segments")
    if plan is not None:
        # One line per shard, "<1-based index> <segment> <segment> ...". With `--workers T`, each line's second field
        # is that shard's worker pool out of T (`worker_split`): `run_sharded.sh` reads it, so the segments' own
        # declarations size the pools and no segment is named in bash.
        if plan < 1:
            raise SystemExit(f"--plan n needs n >= 1, got {plan}")
        total = _int_arg(argv, "--workers")
        workers = worker_split(plan, total, reg) if total is not None else None
        for i, names in enumerate(plan_shards(plan, reg), start=1):
            print(" ".join([str(i), *([str(workers[i - 1])] if workers else []), *names]))
        return 0
    if merge is not None:
        out = merge_shards(merge)
    elif shard is not None:
        out = run_sharded(*shard)
    else:
        mode = next((m for m in reg.modes if f"--{m}" in argv), None)
        out = run(quick="--quick" in argv, mode=mode)
    if out.get("skipped"):
        print(f"smoke: skipped (absent here): {out['skipped']}", file=sys.stderr)
    print(json.dumps(out, indent=2, default=str))
    return 1 if out["errors"] or out["external_requests"] else 0


if __name__ == "__main__":
    sys.modules.setdefault("smoke", sys.modules["__main__"])  # an extension's `import smoke` is this module, not a copy
    sys.exit(main(sys.argv))
