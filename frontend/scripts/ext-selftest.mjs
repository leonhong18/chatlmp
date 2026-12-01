// `npm run test:ext`: the UI extension mechanism end to end, without a browser. Each case loads the core's registries
// and `virtual:chatlmp-ext` through Vite's module runner (the same plugin, alias and resolution as the dev server), with
// CHATLMP_UI_EXT naming the test extensions in test-ext/ (test-ext/README.md), and checks what registered:
//   alpha:beta   both load, in that order (their views, tools and registry items, alpha's first among equals)
//   beta:alpha   the same, the other way round
//   alpha:alpha  a directory listed twice loads once
//   alpha:clash  clash's tool takes alpha's id: start-up stops with an ExtensionConflict naming both extensions
//   (missing)    a directory that does not exist stops the dev server and the build, naming it
// With CHATLMP_UI_EXT set, the extensions it names are loaded too, after the core, and must load without a conflict
// (`CHATLMP_UI_EXT=/path/to/ui npm run test:ext` checks a real extension's ids against the core's and each other's).
// Prints one JSON line per case and exits non-zero if any check fails (tests/test_ui_ext.py runs it).
import path from 'node:path'
import { createServer, createServerModuleRunner } from 'vite'
import { chatlmpExtensions, ExtensionError, FRONTEND } from './extensions.mjs'

// what the core's modules touch at import time (store.ts, pages/registry.ts): just enough of a browser
function browserGlobals() {
  const store = new Map()
  Object.assign(globalThis, {
    window: globalThis,
    location: new URL('http://127.0.0.1/'),
    history: { replaceState() {} },
    localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)) },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    document: { documentElement: { dataset: {} } },
  })
}

const PROBE = `
import '@chatlmp/tools'
import '@chatlmp/pages'
import '@chatlmp/ui/App'
import { everyTool } from '@chatlmp/tools/registry'
import { allPages } from '@chatlmp/pages/registry'
import { caseKinds, colorModes, legendBlocks, mapProviders, sessionHooks, welcomeParts } from '@chatlmp/ext/providers'
import { inspectorSections } from '@chatlmp/ui/inspector-registry'
export async function probe() {
  try {
    const loaded = (await import('virtual:chatlmp-ext')).default
    const ids = (r) => r.all().map((x) => x.id)
    return { ok: true, loaded: loaded.map((e) => e.name), views: allPages().map((p) => p.id), tools: everyTool().map((t) => t.id),
      caseKinds: ids(caseKinds), colorModes: ids(colorModes), legend: ids(legendBlocks), map: ids(mapProviders),
      sessions: ids(sessionHooks), welcome: welcomeParts.all().map((w) => w.clause ?? w.id),
      inspector: inspectorSections('branch').map((p) => p.id) }
  } catch (e) {
    return { ok: false, error: e.name, message: e.message }
  }
}
`

async function load(list, given = false) {
  const env = given ? { ...process.env }
    : { ...process.env, CHATLMP_UI_EXT: list.map((d) => path.join(FRONTEND, 'test-ext', d)).join(path.delimiter), INIT_CWD: FRONTEND }
  let server
  try {
    const probeId = '\0chatlmp-ext-probe'
    server = await createServer({
      configFile: false, root: FRONTEND, logLevel: 'silent', appType: 'custom',
      server: { middlewareMode: true, hmr: false, ws: false },
      plugins: [chatlmpExtensions(env), { name: 'probe', resolveId: (id) => (id === 'chatlmp-ext-probe' ? probeId : null), load: (id) => (id === probeId ? PROBE : null) }],
    })
    const runner = createServerModuleRunner(server.environments.ssr, { hmr: false })
    const mod = await runner.import('chatlmp-ext-probe')
    const out = await mod.probe()
    await runner.close()
    return out
  } catch (e) {
    if (e instanceof ExtensionError) return { ok: false, error: 'ExtensionError', message: e.message }
    throw e
  } finally {
    await server?.close()
  }
}

const failures = []
function check(name, cond, got) {
  console.log(JSON.stringify({ case: name, pass: !!cond, got }))
  if (!cond) failures.push(name)
}
const before = (xs, a, b) => xs.indexOf(a) >= 0 && xs.indexOf(b) > xs.indexOf(a)
const has = (xs, ...want) => want.every((w) => xs.includes(w))

browserGlobals()

const ab = await load(['alpha', 'beta'])
check('alpha:beta loads both, in order', ab.ok && ab.loaded.join() === 'alpha,beta'
  && has(ab.views, 'runs', 'alpha-board', 'beta-board') && has(ab.tools, 'solve', 'alpha-tool', 'beta-tool')
  && has(ab.caseKinds, 'alpha') && before(ab.colorModes, 'alpha-zone', 'beta-zone') && before(ab.legend, 'alpha-legend', 'beta-legend')
  && before(ab.map, 'alpha-map', 'beta-map') && before(ab.sessions, 'alpha-session', 'beta-session')
  && before(ab.welcome, 'then try alpha', 'then try beta') && before(ab.inspector, 'alpha-row', 'beta-row'), ab)

const ba = await load(['beta', 'alpha'])
check('beta:alpha loads both, the other way round', ba.ok && ba.loaded.join() === 'beta,alpha'
  && before(ba.colorModes, 'beta-zone', 'alpha-zone') && before(ba.legend, 'beta-legend', 'alpha-legend')
  && before(ba.map, 'beta-map', 'alpha-map') && before(ba.inspector, 'beta-row', 'alpha-row'), ba)

const aa = await load(['alpha', 'alpha'])
check('a directory listed twice loads once', aa.ok && aa.loaded.join() === 'alpha', aa)

const clash = await load(['alpha', 'clash'])
check('two extensions with one tool id stop start-up, naming both', !clash.ok && clash.error === 'ExtensionConflict'
  && /tool "alpha-tool" is registered by both extension "alpha" \(.*alpha\) and extension "clash" \(.*clash\)/.test(clash.message), clash)

const missing = await load(['no-such-extension'])
check('a missing directory is refused, by name', !missing.ok && missing.error === 'ExtensionError' && /no-such-extension is not a directory/.test(missing.message), missing)

if (process.env.CHATLMP_UI_EXT) {
  const real = await load([], true)
  check(`CHATLMP_UI_EXT loads with no conflict`, real.ok && real.loaded.length > 0, real)
}

if (failures.length) {
  console.error(`ext-selftest: ${failures.length} failed: ${failures.join('; ')}`)
  process.exit(1)
}
console.log('ext-selftest: all passed')
