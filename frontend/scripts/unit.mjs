// `npm run test:unit`: the frontend's unit tests, without a browser. Each `test*` function exported by a
// `unit/*.test.ts` or `unit/*.test.tsx` file runs in its own module graph (a fresh Vite module runner, the same plugin,
// alias and resolution as the dev server, the core alone: CHATLMP_UI_EXT is ignored) over a fresh minimal DOM
// (unit/dom.ts), so module state never leaks from one test into the next. The tests sit outside src/, so the build never
// bundles them; the typecheck covers them (tsconfig.json).
//
//   npm run test:unit                  every test
//   npm run test:unit -- poll          only tests whose file or name contains "poll"
//
// Prints one JSON line per test ({file, test, pass, ms, error?}) and exits non-zero if any fails (tests/test_ui_unit.py).
import fs from 'node:fs'
import path from 'node:path'
import { createServer, createServerModuleRunner } from 'vite'
import { chatlmpExtensions, FRONTEND } from './extensions.mjs'

const UNIT = path.join(FRONTEND, 'unit')
const filter = process.argv[2] ?? ''
const files = fs.readdirSync(UNIT).filter((f) => /\.test\.tsx?$/.test(f)).sort()

const server = await createServer({
  configFile: false, root: FRONTEND, logLevel: 'silent', appType: 'custom',
  server: { middlewareMode: true, hmr: false, ws: false },
  plugins: [chatlmpExtensions({ ...process.env, CHATLMP_UI_EXT: '' })],
})

const failures = []
let ran = 0
async function fresh() {
  const runner = createServerModuleRunner(server.environments.ssr, { hmr: false })
  ;(await runner.import(path.join(UNIT, 'dom.ts'))).install()
  return runner
}

try {
  for (const file of files) {
    const abs = path.join(UNIT, file)
    let names
    {
      const runner = await fresh()
      names = Object.keys(await runner.import(abs)).filter((n) => n.startsWith('test'))
      await runner.close()
    }
    for (const name of names) {
      if (filter && !file.includes(filter) && !name.includes(filter)) continue
      ran++
      const runner = await fresh()
      const t0 = Date.now()
      const out = { file: `unit/${file}`, test: name, pass: true, ms: 0 }
      try {
        const mod = await runner.import(abs)
        await mod[name]()
      } catch (e) {
        out.pass = false
        out.error = (e && e.stack) ? String(e.stack).split('\n').slice(0, 6).join('\n') : String(e)
        failures.push(`${file}::${name}`)
      }
      out.ms = Date.now() - t0
      console.log(JSON.stringify(out))
      await runner.close()
    }
  }
} finally {
  await server.close()
}

if (!ran) {
  console.error(`unit: no test matched ${JSON.stringify(filter)}`)
  process.exit(1)
}
if (failures.length) {
  console.error(`unit: ${failures.length} of ${ran} failed: ${failures.join('; ')}`)
  process.exit(1)
}
console.log(`unit: all ${ran} passed`)
process.exit(0)
