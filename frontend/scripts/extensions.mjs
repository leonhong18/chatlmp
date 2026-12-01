// UI extensions: directories of modules that register pages, tools and providers with the shell's registries, loaded
// through the virtual module `virtual:chatlmp-ext` (docs/extending.md, "UI extensions"). One reader of
// CHATLMP_UI_EXT for the dev server and the build (vite.config.ts), the typecheck (scripts/typecheck.mjs) and the
// extension self-test (scripts/ext-selftest.mjs).
//
//   CHATLMP_UI_EXT=/path/to/ui                      one extension
//   CHATLMP_UI_EXT=/path/to/a:/path/to/b:/path/c    several (';' on Windows): they load in this order, each after the
//                                                   core's own registrations, so an extension may import a module of
//                                                   one listed before it
//
// Relative paths resolve against the directory the command was started from (npm's INIT_CWD, else the current one).
// Each directory holds an `index.ts` (or `.tsx`, `.js`) that imports the rest. Its name, used in messages, is the
// `name` in its package.json if it has one, else the directory's own name. Listing one directory twice loads it once.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
export const SRC = path.join(FRONTEND, 'src')
export const VARIABLE = 'CHATLMP_UI_EXT'
const ENTRIES = ['index.ts', 'index.tsx', 'index.js']

export class ExtensionError extends Error {}

/** The extensions `env` names, in load order: `{ name, dir, entry }`, `dir` and `entry` absolute and real. */
export function extensions(env = process.env) {
  const raw = env[VARIABLE] ?? ''
  const base = env.INIT_CWD || process.cwd()
  const out = []
  const seen = new Set()
  for (const part of raw.split(path.delimiter).map((s) => s.trim()).filter(Boolean)) {
    const given = path.resolve(base, part)
    if (!fs.existsSync(given) || !fs.statSync(given).isDirectory()) {
      throw new ExtensionError(`${VARIABLE}: ${part} is not a directory (resolved to ${given})`)
    }
    const dir = fs.realpathSync(given)
    if (seen.has(dir)) continue
    seen.add(dir)
    const entry = ENTRIES.map((f) => path.join(dir, f)).find((f) => fs.existsSync(f))
    if (!entry) throw new ExtensionError(`${VARIABLE}: ${dir} has no ${ENTRIES.join(', ')} to load`)
    if (dir === SRC || dir.startsWith(SRC + path.sep)) throw new ExtensionError(`${VARIABLE}: ${dir} is inside the core's src/`)
    out.push({ name: nameOf(dir), dir, entry })
  }
  return out
}

function nameOf(dir) {
  try {
    const n = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8')).name
    if (typeof n === 'string' && n) return n
  } catch { /* no package.json: the directory's name */ }
  return path.basename(dir)
}

/** The packages the frontend depends on: an extension's bare imports of them resolve to this frontend's copy (two
 * copies of Preact or its signals break rendering and reactivity). */
export function dependencies() {
  const pkg = JSON.parse(fs.readFileSync(path.join(FRONTEND, 'package.json'), 'utf8'))
  return Object.keys(pkg.dependencies ?? {})
}

const VIRTUAL = 'virtual:chatlmp-ext'
const ENTER = `${VIRTUAL}/enter/`

/** The virtual module's source: each extension's entry, in order, each after a marker module that tells the host which
 * extension the registrations that follow belong to (ES imports evaluate depth-first in order), then the seal. */
export function virtualSource(exts) {
  const lines = exts.flatMap((e, i) => [`import ${JSON.stringify(ENTER + i)}`, `import ${JSON.stringify(e.entry)}`])
  lines.push("import { sealExtensions } from '@chatlmp/ext/host'", 'export default sealExtensions()')
  return lines.join('\n') + '\n'
}

function enterSource(e, i) {
  return `import { enterExtension } from '@chatlmp/ext/host'\nenterExtension(${JSON.stringify({ name: e.name, dir: e.dir, index: i })})\n`
}

/** The Vite plugin: `virtual:chatlmp-ext`, the `@chatlmp/*` alias to the core's src/, one copy of each dependency, and
 * the dev server allowed to serve the extension directories. A bad CHATLMP_UI_EXT stops the dev server or build. */
export function chatlmpExtensions(env = process.env) {
  const exts = extensions(env)
  return {
    name: 'chatlmp-extensions',
    enforce: 'pre',
    config() {
      return {
        resolve: { alias: [{ find: /^@chatlmp\//, replacement: SRC + '/' }], dedupe: dependencies() },
        // JSX in an extension's files compiles as the core's does (tsconfig.json: Preact's automatic runtime), whatever
        // tsconfig sits near them
        oxc: { jsx: { runtime: 'automatic', importSource: 'preact' } },
        server: { fs: { allow: [FRONTEND, ...exts.map((e) => e.dir)] } },
      }
    },
    configResolved(config) {
      if (exts.length) config.logger.info(`UI extensions: ${exts.map((e) => `${e.name} (${e.dir})`).join(', ')}`)
    },
    resolveId(id) {
      if (id === VIRTUAL || id.startsWith(ENTER)) return '\0' + id
      return null
    },
    load(id) {
      if (id === '\0' + VIRTUAL) return virtualSource(exts)
      if (id.startsWith('\0' + ENTER)) {
        const i = Number(id.slice(ENTER.length + 1))
        return enterSource(exts[i], i)
      }
      return null
    },
  }
}
