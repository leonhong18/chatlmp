// Renders pieces of the Markets view to text, without a browser: `node ui_render.mjs <core frontend dir> <extension dir>`.
// Loads the extension's modules through Vite's module runner with the core's own plugin (the `@chatlmp/*` alias and
// Preact's JSX), as the core's ext-selftest does, then walks the virtual DOM a component returns: a function component
// is called with its props (only hook-free components are rendered this way). Prints one JSON line:
//   {answered, answeredReal, answeredRefused, banner, bannerReal, bannerUnknown}: each the
//   text the piece shows, or null
//   when the module does not export the piece. tests/test_guides_and_labels.py reads it.
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const [frontend, ext] = process.argv.slice(2).map((p) => path.resolve(p))
const { createServer, createServerModuleRunner } = await import(pathToFileURL(path.join(frontend, 'node_modules', 'vite', 'dist', 'node', 'index.js')).href)
const { chatlmpExtensions } = await import(pathToFileURL(path.join(frontend, 'scripts', 'extensions.mjs')).href)

// what the core's modules and the view's state touch at import time: just enough of a browser
const store = new Map()
Object.assign(globalThis, {
  window: globalThis, location: new URL('http://127.0.0.1/?view=markets'), history: { replaceState() {} },
  localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
  matchMedia: () => ({ matches: false, addEventListener() {} }), document: { documentElement: { dataset: {} } },
})

const PROBE = `
import * as common from ${JSON.stringify(path.join(ext, 'panels', 'common.tsx'))}
import * as view from ${JSON.stringify(path.join(ext, 'markets.tsx'))}
import { OpError } from ${JSON.stringify(path.join(ext, 'api.ts'))}
export { common, view, OpError }
`

function text(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(text).join(' ')
  if (typeof node.type === 'function') return text(node.type(node.props))
  return text(node.props?.children)
}

const env = { ...process.env, CHATLMP_UI_EXT: ext, INIT_CWD: frontend }
const probeId = '\0labels-probe'
const server = await createServer({
  configFile: false, root: frontend, logLevel: 'silent', appType: 'custom',
  server: { middlewareMode: true, hmr: false, ws: false },
  plugins: [chatlmpExtensions(env), { name: 'labels-probe', resolveId: (id) => (id === 'labels-probe' ? probeId : null),
    load: (id) => (id === probeId ? PROBE : null) }],
})
const out = {}
try {
  const runner = createServerModuleRunner(server.environments.ssr, { hmr: false })
  const { common, view, OpError } = await runner.import('labels-probe')
  const doc = (extra) => ({ command: 'markets.decompose', ok: true, reasons: [], notes: [], ...extra,
    provenance: { run: 'r', terms: [], read: {}, synthetic: !!extra.synthetic, basis: extra.synthetic ? 'synthetic' : 'published' } })
  const answer = (data, error = null) => ({ data, error, loading: false, reload() {} })
  const show = (a) => text(common.Answered({ a, what: 'Prices', loading: 'loading', children: () => 'THE PANEL' }))
  out.answered = show(answer(doc({ synthetic: 'SYNTHETIC: what this result read is invented test data (made up). Never present these numbers as real.',
    issues: ['2026-01-05: a row repeated'], market_notes: ['this market posts congestion with its sign flipped'] })))
  out.answeredReal = show(answer(doc({ issues: [], market_notes: [] })))
  out.answeredRefused = show(answer(null, new OpError('unavailable', 'no prices', 'file a day', { cause: 'no_data', reason: 'no prices' })))
  const Banner = view.InventedData
  if (typeof Banner === 'function') {
    out.banner = text(Banner({ market: { id: 'fx', synthetic: 'invented for a demo' } }))
    out.bannerReal = text(Banner({ market: { id: 'fx', synthetic: null } }))
    out.bannerUnknown = text(Banner({ market: { id: 'fx', synthetic: "its synthetic_mark() failed: RuntimeError: boom" } }))
  } else {
    out.banner = out.bannerReal = out.bannerUnknown = null
  }
  await runner.close()
} finally {
  await server.close()
}
console.log(JSON.stringify(out))
