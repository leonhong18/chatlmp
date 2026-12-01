// The invented-data check of the Markets view (a panel showing invented data says so), for chatlmp-markets and every
// package that adds sections:
//   node marks.mjs <core frontend dir>     (CHATLMP_UI_EXT names chatlmp-markets' frontend-ext first, then the packages')
// reads one JSON document on stdin:
//   {market: <one row of `markets list --market <id>`>, day: "YYYY-MM-DD",
//    answers: {<op name or URL path>: <the op's document>}, default: <a document for any other op, or null>}
// and renders, without a browser, each generic panel of the view (its package sections left out) and each section a
// loaded extension registered for that market (`<market>:<panel>:<name>` or `*:<panel>:<name>`), each on its own, with
// every request answered from `answers` by its op name (`/api/<route>/op/<name>`, the view's route or a package's own),
// else its path; an op with no answer is refused as `unavailable` and listed. It prints one JSON line:
//   {panels: {<panel>: piece}, sections: {<id>: piece}, unknown_panels: [...]}
//   piece = {text, asked: [op], answered: [the answers key that served it, '*' for default], unanswered: [op],
//            errors: [message]}
// `chatlmp_markets.testing.ui_marks` runs it and `missing_marks` says which piece fetched a marked answer and showed
// no mark. The rendering is real Preact components called with their props and a stand-in for `preact/hooks`
// (effects run after each pass, state set by them re-renders, until nothing changes); a component that throws is
// left out of the text and named in `errors`. Elements contribute their text only. No DOM is needed: the core's
// frontend installs none, and nothing here reaches a network.
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const KIT = path.dirname(fileURLToPath(import.meta.url))
const EXT = path.resolve(KIT, '..')  // this kit's own extension: the Markets view
const frontend = path.resolve(process.argv[2] ?? '')
const input = JSON.parse(await new Promise((ok) => { let s = ''; process.stdin.on('data', (c) => { s += c }); process.stdin.on('end', () => ok(s)) }))
const { market, day = null, answers = {}, default: fallback = null } = input

// The generic panels, by the id `state.ts` gives them; a panel added there and not here is reported (`unknown_panels`).
const PANELS = {
  prices: ['panels/prices.tsx', 'PricesPanel'], constraints: ['panels/constraints.tsx', 'ConstraintsPanel'],
  losses: ['panels/losses.tsx', 'LossesPanel'], reserves: ['panels/reserves.tsx', 'ReservesPanel'],
  scoreboard: ['panels/scoreboard.tsx', 'ScoreboardPanel'],
}

// what the core's modules and the view's state touch at import time: just enough of a browser
const store = new Map()
const at = (panel) => new URL(`http://127.0.0.1/?view=markets&market=${encodeURIComponent(market.id)}${day ? `&mday=${day}` : ''}&mpanel=${panel}`)
Object.assign(globalThis, {
  window: globalThis, location: at('prices'), history: { replaceState() {} },
  localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
  matchMedia: () => ({ matches: false, addEventListener() {} }), document: { documentElement: { dataset: {} } },
})

// Every op route answers by the op's name: the view's `/api/markets/op/<name>` and a package's own `/api/<route>/op/<name>`
// alike; any other path by the path itself. A request nothing answers is refused, and listed in `unanswered`, so a
// piece is never passed because the check had nothing to give it.
let asked = [], answered = [], unanswered = []
globalThis.fetch = async (url) => {
  const p = new URL(String(url), 'http://127.0.0.1/').pathname
  const m = p.match(/^\/api\/[^/]+\/op\/([^/]+)$/)
  const name = m ? decodeURIComponent(m[1]) : p
  asked.push(name)
  const key = name in answers ? name : p in answers ? p : fallback != null ? '*' : null  // which answer serves it
  const doc = key === '*' ? fallback : key == null ? null : answers[key]
  if (doc == null) {
    unanswered.push(name)
    return { ok: true, status: 200, statusText: 'OK',
      json: async () => ({ error: { code: 'unavailable', message: `the check has no answer for ${name}`, fix: null, details: {} } }) }
  }
  if (!doc.error) answered.push(key)
  return { ok: true, status: 200, statusText: 'OK', json: async () => structuredClone(doc) }
}

// `preact/hooks` as one record of slots per component, keyed by its place in the tree
const HOOKS = `
export const __probe = { cur: null, dirty: false, effects: [], ids: 0 }
const slot = () => { const r = __probe.cur; if (!r) throw new Error('a hook was called outside a component'); return r.s[r.i++] ??= {} }
const moved = (a, b) => !a || !b || a.length !== b.length || a.some((x, i) => !Object.is(x, b[i]))
export function useReducer(reducer, arg, init) {
  const c = slot()
  if (!('v' in c)) c.v = init ? init(arg) : arg
  c.reducer = reducer
  c.dispatch ??= (a) => { const v = c.reducer(c.v, a); if (!Object.is(v, c.v)) { c.v = v; __probe.dirty = true } }
  return [c.v, c.dispatch]
}
export const useState = (init) => useReducer((s, a) => (typeof a === 'function' ? a(s) : a), init, (x) => (typeof x === 'function' ? x() : x))
export function useEffect(fn, deps) {
  const c = slot()
  if (c.ran && deps && !moved(c.deps, deps)) return
  c.ran = true
  c.deps = deps
  __probe.effects.push(() => { if (typeof c.cleanup === 'function') c.cleanup(); c.cleanup = fn() })
}
export const useLayoutEffect = useEffect
export function useMemo(fn, deps) {
  const c = slot()
  if (!c.ran || !deps || moved(c.deps, deps)) { c.ran = true; c.deps = deps; c.v = fn() }
  return c.v
}
export const useCallback = (fn, deps) => useMemo(() => fn, deps)
export const useRef = (v) => useMemo(() => ({ current: v }), [])
export const useContext = (ctx) => (ctx && ('__' in ctx ? ctx.__ : ctx._defaultValue))
export function useId() { const c = slot(); return (c.id ??= 'p' + (++__probe.ids)) }
export function useErrorBoundary() { slot(); return [undefined, () => {}] }
export function useImperativeHandle() { slot() }
export function useDebugValue() {}
`
const PROBE = `
import { h } from 'preact'
import { __probe } from 'preact/hooks'
import ext from 'virtual:chatlmp-ext'
import { sectionsFor } from '@chatlmp/ext/providers'
import * as common from ${JSON.stringify(path.join(EXT, 'panels', 'common.tsx'))}
import * as state from ${JSON.stringify(path.join(EXT, 'state.ts'))}
${Object.entries(PANELS).map(([id, [file]]) => `import * as panel_${id} from ${JSON.stringify(path.join(EXT, file))}`).join('\n')}
export const panels = { ${Object.keys(PANELS).map((id) => `${id}: panel_${id}`).join(', ')} }
export { h, __probe, ext, sectionsFor, common, state }
`

const { createServer, createServerModuleRunner } = await import(pathToFileURL(path.join(frontend, 'node_modules', 'vite', 'dist', 'node', 'index.js')).href)
const { chatlmpExtensions } = await import(pathToFileURL(path.join(frontend, 'scripts', 'extensions.mjs')).href)
const ids = { probe: '\0marks-probe', hooks: '\0marks-hooks' }
// A server-side run hands a bare `preact/hooks` to Node (an external), past any resolver, so every source file of the
// core and of the extensions (never a dependency in node_modules) imports the stand-in by a name of its own instead.
const HOOKS_IMPORT = /(['"])preact\/hooks\1/g
const server = await createServer({
  configFile: false, root: frontend, logLevel: 'silent', appType: 'custom',
  server: { middlewareMode: true, hmr: false, ws: false },
  plugins: [
    { name: 'marks-hooks', enforce: 'pre',
      resolveId: (id) => (id === 'marks-hooks' ? ids.hooks : id === 'marks-probe' ? ids.probe : null),
      load: (id) => (id === ids.hooks ? HOOKS : id === ids.probe ? PROBE.replace(HOOKS_IMPORT, "'marks-hooks'") : null),
      transform: (code, id) => (!id.startsWith('\0') && !id.includes(`${path.sep}node_modules${path.sep}`) && code.includes('preact/hooks')
        ? code.replace(HOOKS_IMPORT, "'marks-hooks'") : null) },
    chatlmpExtensions({ ...process.env, INIT_CWD: frontend }),
  ],
})

async function flush() {
  for (let i = 0; i < 3; i++) await new Promise((ok) => setTimeout(ok, 0))
}

/** The text `vnode` shows once every effect and the state it set have settled. */
async function render(mod, vnode, skip = new Set()) {
  const hooks = mod.__probe
  const records = new Map()
  const errors = []
  const walk = (node, where) => {
    if (node == null || typeof node === 'boolean') return ''
    if (typeof node === 'string' || typeof node === 'number' || typeof node === 'bigint') return String(node)
    if (Array.isArray(node)) return node.map((x, i) => walk(x, `${where}.${i}`)).join(' ')
    if (typeof node === 'object' && typeof node.peek === 'function' && 'value' in node) return walk(node.value, where)  // a signal
    if (typeof node !== 'object' || !('type' in node)) return ''
    const t = node.type
    if (typeof t !== 'function') return walk(node.props?.children, `${where}<${String(t)}`)
    if (skip.has(t)) return ''
    const key = `${where}/${t.displayName || t.name || 'C'}${node.key != null ? `#${node.key}` : ''}`
    let rec = records.get(key)
    if (!rec) records.set(key, (rec = { s: [], i: 0 }))
    rec.i = 0
    const before = hooks.cur
    hooks.cur = rec
    let out
    try {
      if (t.prototype && typeof t.prototype.render === 'function') {
        rec.inst ??= Object.assign(new t(node.props), { state: {} })
        rec.inst.props = node.props
        out = rec.inst.render(node.props, rec.inst.state ?? {})
      } else {
        out = t(node.props)
      }
    } catch (e) {
      errors.push(`${t.displayName || t.name || 'a component'}: ${e?.message ?? e}`)
      return ''
    } finally {
      hooks.cur = before
    }
    return walk(out, key)
  }
  let text = ''
  for (let pass = 0; pass < 30; pass++) {
    hooks.dirty = false
    hooks.effects = []
    text = walk(vnode, 'root').replace(/\s+/g, ' ').trim()
    const effects = hooks.effects
    hooks.effects = []
    for (const run of effects) {
      try { run() } catch (e) { errors.push(`an effect: ${e?.message ?? e}`) }
    }
    await flush()
    if (!hooks.dirty && !effects.length) break
  }
  return { text, errors }
}

async function piece(mod, vnode, skip) {
  asked = []
  answered = []
  unanswered = []
  const { text, errors } = await render(mod, vnode, skip)
  return { text, asked: [...new Set(asked)], answered: [...new Set(answered)], unanswered: [...new Set(unanswered)], errors }
}

const out = { panels: {}, sections: {}, unknown_panels: [] }
try {
  const runner = createServerModuleRunner(server.environments.ssr, { hmr: false })
  const mod = await runner.import('marks-probe')
  const { h, state, common, panels } = mod
  out.unknown_panels = state.PANELS.map((p) => p.id).filter((id) => !(id in PANELS))
  state.markets.value = [market]
  state.activeMarket.value = market.id
  state.activeDay.value = day
  for (const [id, [, name]] of Object.entries(PANELS)) {
    globalThis.location = at(id)
    state.activePanel.value = id
    // the panel alone: the sections it lists after its content are checked one by one below
    out.panels[id] = await piece(mod, h(panels[id][name], { m: market, day }), new Set([common.Sections]))
  }
  for (const s of mod.sectionsFor(state.VIEW)) {
    const [owner, panel] = s.id.split(':')
    if (owner !== market.id && owner !== '*') continue
    globalThis.location = at(panel)
    state.activePanel.value = panel
    out.sections[s.id] = await piece(mod, h(s.Component, {}))
  }
  await runner.close()
} finally {
  await server.close()
}
console.log(JSON.stringify(out))
