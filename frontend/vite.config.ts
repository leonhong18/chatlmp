import { defineConfig, type Plugin } from 'vite'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
// UI extensions (CHATLMP_UI_EXT, docs/extending.md "UI extensions"): the virtual module, the @chatlmp/* alias, dedupe
import { chatlmpExtensions } from './scripts/extensions.mjs'

const API = `http://127.0.0.1:${process.env.CHATLMP_API_PORT || process.env.GRID_STUDIO_API_PORT || 8770}` // scripts/dev passes the port (the second name is the deprecated earlier one, packages/solver/src/chatlmp/legacy.py)
// this file's directory: the config loads as an ES module, where `__dirname` is not defined
const HERE = fileURLToPath(new URL('.', import.meta.url))
const FONTS = path.join(HERE, 'public', 'fonts')
const MODULES = path.join(HERE, 'node_modules')

// Glyph ranges outside the copied Latin sets answer with an empty PBF (MapLibre then skips them),
// so labels never trigger 404s or external requests.
function glyphFallback(): Plugin {
  return {
    name: 'glyph-fallback',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const m = req.url?.match(/^\/fonts\/([^/]+)\/(\d+-\d+)\.pbf/)
        if (!m) return next()
        const file = path.join(FONTS, decodeURIComponent(m[1]), `${m[2]}.pbf`)
        if (fs.existsSync(file)) return next()
        res.setHeader('Content-Type', 'application/x-protobuf')
        res.end(Buffer.alloc(0))
      })
    },
  }
}

// pmtiles' npm package names its licence (BSD-3-Clause) and its author but ships no licence text and no copyright
// line, so the standard BSD-3-Clause text is written out here, under the holder the package names; the project's own
// copy is in its repository.
const PMTILES_NOTICE = `pmtiles' npm package states its licence as "BSD-3-Clause" and its author as Brandon Liu, and ships no licence
text or copyright line of its own. Its repository, https://github.com/protomaps/PMTiles, holds the project's own
copy. The standard BSD-3-Clause text:

Copyright (c) the pmtiles authors (the package names Brandon Liu)

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote
   products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.`

/** A package's licence text: its LICENSE/LICENCE/COPYING file, else its README's licence section (murmurhash-js keeps
 *  its MIT notice there); null when it has neither. */
function licenceText(dir: string): string | null {
  if (!fs.existsSync(path.join(dir, 'package.json'))) return null
  const files = fs.readdirSync(dir)
  const file = files.find((f) => /^(licen[cs]e|copying)([.-][\w.-]*)?$/i.test(f))
  if (file) return fs.readFileSync(path.join(dir, file), 'utf8').trim()
  const readme = files.find((f) => /^readme(\.md)?$/i.test(f))
  if (!readme) return null
  const lines = fs.readFileSync(path.join(dir, readme), 'utf8').split('\n')
  const start = lines.findIndex((l) => /^#+\s*licen[cs]e\b/i.test(l))
  if (start < 0) return null
  const end = lines.findIndex((l, i) => i > start && /^#+\s/.test(l))
  return lines.slice(start + 1, end < 0 ? undefined : end).join('\n').trim()
}

/** A package.json `license` as a heading shows it: an SPDX expression in brackets, without doubling a pair it has. */
function licenceLabel(meta: { license?: string }): string {
  const licence = meta.license ?? 'no licence stated'
  return licence.startsWith('(') ? licence : `(${licence})`
}

// Vite's `build.license` (below) writes one entry per npm package the bundle imports, so it records MapLibre GL JS's own
// licence but not the libraries MapLibre inlines in its prebuilt bundles (dist/maplibre-gl.mjs and the worker), and
// pmtiles' entry has no text. This writes those notices beside it, as licenses/inlined.md (THIRD_PARTY.md,
// "Dependencies"). The inlined packages are read from MapLibre's own source maps, so the list follows an upgrade, and
// each text from that package in node_modules; a notice it cannot find stops the build.
function inlinedNotices(): Plugin {
  return {
    name: 'inlined-notices',
    apply: 'build',
    generateBundle() {
      // package -> the packages it reached MapLibre's bundles through ('' when MapLibre inlined it itself)
      const inlined = new Map<string, Set<string>>()
      const name = (p: string) => p.split('/').slice(0, p.startsWith('@') ? 2 : 1).join('/')
      for (const map of ['maplibre-gl.mjs.map', 'maplibre-gl-worker.mjs.map']) {
        const { sources } = JSON.parse(fs.readFileSync(path.join(MODULES, 'maplibre-gl', 'dist', map), 'utf8'))
        for (const source of sources as string[]) {
          const parts = source.split('node_modules/').slice(1) // outermost package first, the inlined one last
          if (!parts.length) continue // MapLibre's own source
          const own = name(parts[parts.length - 1])
          if (own === 'maplibre-gl') continue
          if (!inlined.has(own)) inlined.set(own, new Set())
          inlined.get(own)!.add(parts.length > 1 ? name(parts[0]) : '')
        }
      }
      const out = [
        '# Libraries inlined in bundled packages',
        '',
        "MapLibre GL JS's prebuilt bundles carry these libraries inside them (read from MapLibre's own source maps), so",
        "dependencies.md, which lists one entry per npm package, shows MapLibre's licence alone. Their notices, and the",
        "BSD-3-Clause text pmtiles' npm package does not ship, follow.",
        '',
      ]
      for (const [pkg, vias] of [...inlined].sort(([a], [b]) => a.localeCompare(b))) {
        const dirs = [path.join(MODULES, pkg), ...[...vias].filter(Boolean).map((v) => path.join(MODULES, v, 'node_modules', pkg))]
        const dir = dirs.find((d) => licenceText(d) !== null)
        if (!dir) throw new Error(`inlined-notices: no licence text found for ${pkg}, which maplibre-gl inlines`)
        const meta = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
        const routes = [...vias].sort().map((v) => (v ? `maplibre-gl through ${v}` : 'maplibre-gl')).join(' and ')
        out.push(`## ${pkg} ${licenceLabel(meta)}`, '', `Inlined in ${routes}; the text is that of ${pkg} ${meta.version}.`, '',
          licenceText(dir)!, '')
      }
      if (licenceText(path.join(MODULES, 'pmtiles')) === null) {
        const meta = JSON.parse(fs.readFileSync(path.join(MODULES, 'pmtiles', 'package.json'), 'utf8'))
        out.push(`## pmtiles ${licenceLabel(meta)}`, '', `Bundled by Vite (dependencies.md lists it, without a text); this is for ` +
          `pmtiles ${meta.version}.`, '', PMTILES_NOTICE, '')
      }
      this.emitFile({ type: 'asset', fileName: 'licenses/inlined.md', source: out.join('\n') })
    },
  }
}

export default defineConfig({
  plugins: [chatlmpExtensions(), glyphFallback(), inlinedNotices()],
  server: {
    host: '127.0.0.1',
    port: 5180,
    strictPort: true,
    cors: false, // the UI is same-origin through the proxy; no other page may read the API through it (docs/security.md)
    proxy: {
      '/api': { target: API, ws: true, changeOrigin: false },
      '/tiles': { target: API },
    },
  },
  // license: the bundled dependencies' licence texts, written beside the fonts' licences (THIRD_PARTY.md); the
  // libraries inlined inside them are inlinedNotices' licenses/inlined.md
  build: { target: 'es2022', chunkSizeWarningLimit: 2000, license: { fileName: 'licenses/dependencies.md' } },
})
