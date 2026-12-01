import { effect } from '@preact/signals'
import { render } from 'preact'
import { boot } from './actions'
import { api } from './api'
import { clickHandler, createMap } from './map/map'
import * as S from './store'
import './styles/app.css'
import { applyTokens } from './themes/tokens'
import { getTool, liveTool } from './tools'
import { settleView } from './pages'
import { App } from './ui/App'
import './ui/inspector-edits' // the inspectors' editors register their sections (ui/inspector-registry.ts)

effect(() => applyTokens(S.themeId.value, S.mode.value))

// The UI extensions (CHATLMP_UI_EXT, docs/extending.md "UI extensions") register after the core's modules, in the order
// the variable lists them; two registering one id stop here, with both named, before anything renders.
try {
  const loaded = (await import('virtual:chatlmp-ext')).default
  ;(window as any).__chatlmpExtensions = loaded.map((e) => e.name)
} catch (e) {
  const card = document.createElement('pre')
  card.className = 'ext-error'
  card.textContent = `The UI extensions could not be loaded.\n\n${(e as Error).message}`
  document.getElementById('app')!.appendChild(card)
  throw e
}
// a link's ?view= or ?tool= that names nothing registered (another build's page, a typo) falls back
settleView()
if (!getTool(S.activeTool.value)) S.activeTool.value = 'solve'

// The interface comes first in the document so Tab reaches the top bar before the map's own controls.
const root = document.getElementById('app')!
const ui = document.createElement('div')
ui.id = 'ui'
root.appendChild(ui)
const mapEl = document.createElement('div')
mapEl.id = 'map'
// a landmark, so the map's own controls (scale, attribution) are inside one (MapLibre makes its canvas a region named
// "Map": this one has its own name); a page open over it hides it (pages.css)
mapEl.setAttribute('role', 'region')
mapEl.setAttribute('aria-label', 'Network map')
root.appendChild(mapEl)
render(<App />, ui)

// the map's first style must know whether there is a basemap to draw (a missing one is a 404 and a console error)
S.basemap.value = await api.health().then((h) => h.basemap, () => false)
createMap(mapEl)

clickHandler.fn = (kind, id, at) => {
  if (liveTool()?.onMapClick?.(kind, id, at)) return
  if (kind === 'none') { S.selection.value = null; return }
  S.selection.value = { kind, id } as S.Selection
  S.inspectorOpen.value = true
}

boot()
