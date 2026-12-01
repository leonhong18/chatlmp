// `npm run typecheck`: the core alone (tsconfig.json), or with the UI extensions CHATLMP_UI_EXT names
// (scripts/extensions.mjs). With extensions, a generated tsconfig extends the core's: it adds their directories and
// resolves their bare imports (preact, @preact/signals, maplibre-gl, …) and `@chatlmp/*` to this frontend.
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { ExtensionError, extensions, FRONTEND, SRC } from './extensions.mjs'

let exts
try {
  exts = extensions()
} catch (e) {
  if (!(e instanceof ExtensionError)) throw e
  console.error(e.message)
  process.exit(2)
}

let project = path.join(FRONTEND, 'tsconfig.json')
if (exts.length) {
  const dir = path.join(FRONTEND, 'node_modules', '.cache', 'chatlmp-ext')
  fs.mkdirSync(dir, { recursive: true })
  const modules = path.join(FRONTEND, 'node_modules')
  const config = {
    extends: project,
    compilerOptions: {
      paths: { '@chatlmp/*': [path.join(SRC, '*')], '*': [path.join(modules, '@types', '*'), path.join(modules, '*')] },
    },
    include: [SRC, ...exts.map((e) => e.dir)],
    exclude: exts.map((e) => path.join(e.dir, 'node_modules')),
  }
  project = path.join(dir, 'tsconfig.json')
  fs.writeFileSync(project, JSON.stringify(config, null, 2) + '\n')
  console.log(`typecheck: the core and ${exts.map((e) => `${e.name} (${e.dir})`).join(', ')}`)
} else {
  console.log('typecheck: the core (no CHATLMP_UI_EXT)')
}
const tsc = path.join(FRONTEND, 'node_modules', '.bin', process.platform === 'win32' ? 'tsc.cmd' : 'tsc')
const r = spawnSync(tsc, ['--noEmit', '-p', project], { stdio: 'inherit', cwd: FRONTEND })
process.exit(r.status ?? 1)
