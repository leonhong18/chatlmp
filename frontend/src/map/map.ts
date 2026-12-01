// The geographic one-line: MapLibre over the self-hosted basemap, with the network drawn from the
// session's topology and styled from solve results through feature state (no re-tiling on updates).
/* eslint-disable @typescript-eslint/no-explicit-any */
import { effect, signal, untracked } from '@preact/signals'
import * as maplibregl from 'maplibre-gl'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import type { Map as MLMap } from 'maplibre-gl'
import { Protocol } from 'pmtiles'
import 'maplibre-gl/dist/maplibre-gl.css'
import { basemapLayers, placeLabelLayers } from '../themes/basemap'
import { LOAD_STOPS, mix, rampColor, theme, VOLT_STOPS, type GridPalette } from '../themes/themes'
import { view } from '../pages/registry'
import type { Network } from '../api'
import { colorModes, contourModes, mapProviders, type MapProvider, overlayRoles } from '../ext/providers'
import * as S from '../store'
import { contourBands } from './contour'
import { FlowLayer, toMercator } from './flow-layer'

export const hover = signal<{ x: number; y: number; kind: 'branch' | 'sub'; id: number } | null>(null)
export const mapReady = signal(false)
export const override = S.override

let map: MLMap
const flow = new FlowLayer()
let styleKey = ''
let currentLoad: Float32Array<ArrayBufferLike> = new Float32Array(0) // the loading values currently set on the map
let tweenRaf = 0

const kvClass = (kv: number) => (kv >= 600 ? 6 : kv >= 450 ? 5 : kv >= 300 ? 4 : kv >= 200 ? 3 : kv >= 100 ? 2 : kv >= 60 ? 1 : 0)
const CLASS_KEYS = ['dist', 'v69', 'v115', 'v230', 'v345', 'v500', 'v765']

function palette() {
  const t = theme(S.themeId.value)
  const m = t.modes[S.mode.value]
  return { t, m, g: m.grid as GridPalette }
}

// What registered map providers change (ext/providers.ts MapProvider): read through these, never by name.
const providers = () => mapProviders.all()
const first = <T,>(f: (p: MapProvider) => T | null | undefined, before?: boolean): T | null => {
  for (const p of providers()) {
    if (before !== undefined && ((p.order ?? 50) < 50) !== before) continue
    const v = f(p)
    if (v != null) return v
  }
  return null
}
/** Whether a station (by key) is drawn where it is: false for one a provider says has no position of its own. */
const placedAt = (net: Network, key: number) => providers().every((p) => !p.placed || p.placed(net, key))

// A geographic case draws over the basemap when the API has one; without it, on the schematic cases' plain ground.
const withBasemap = () => (S.network.value?.case.geo ?? true) && S.basemap.value

/** Where the map's own files (glyphs, the basemap archive) are served: beside the page's assets, so a build made for
 * a sub-path (`vite build --base`) finds them there too. Absolute, as MapLibre needs; the `{…}` tokens are appended
 * after, since `URL` would escape them. */
export function resourceBase(base = import.meta.env.BASE_URL, page = document.baseURI): string {
  return new URL(base, page).href
}

/** The credit a case's data asks for (the network payload's plain-text `case.attribution`: OpenStreetMap's ODbL names
 * every map drawn from the network) as the attribution control's HTML: the text escaped, its web addresses links.
 * It rides on the `branches` source, so it shows with or without a basemap; undefined when the case asks for none. */
export function attributionHtml(text: string | null | undefined): string | undefined {
  if (!text?.trim()) return undefined
  const esc = text.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)
  return esc.replace(/https?:\/\/[^\s()<>"]+[^\s()<>".,;:]/g, (u) => `<a href="${u}">${u}</a>`)
}

function buildStyle(): any {
  const { t, m } = palette()
  const base = withBasemap()
  const root = resourceBase()
  return {
    version: 8,
    name: `Chat LMP ${t.name} ${S.mode.value}`,
    glyphs: `${root}fonts/{fontstack}/{range}.pbf`,
    sources: base ? { basemap: { type: 'vector', url: `pmtiles://${root}tiles/basemap.pmtiles`,
      attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · Protomaps' } } : {},
    layers: basemapLayers(t, m, S.mode.value === 'dark', base),
  }
}

export function createMap(container: HTMLElement) {
  // The worker is a self-contained module; point MapLibre at Vite's copy so it loads in dev and build.
  maplibregl.setWorkerUrl(workerUrl)
  const protocol = new Protocol()
  maplibregl.addProtocol('pmtiles', protocol.tile)
  map = new maplibregl.Map({
    container,
    style: buildStyle(),
    center: [-99.2, 31.2],
    zoom: 5.4,
    minZoom: 3.5,
    maxZoom: 15,
    attributionControl: { compact: true },
    dragRotate: false,
    pitchWithRotate: false,
    // MSAA only below 2× pixel density: on a retina screen the four samples cost more fill than they show
    canvasContextAttributes: { antialias: (window.devicePixelRatio || 1) < 2, preserveDrawingBuffer: true },
  } as any)
  map.touchZoomRotate.disableRotation()
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right')
  map.addControl(new maplibregl.ScaleControl({ unit: 'imperial' }), 'bottom-right')
  map.on('style.load', () => {
    forgetPushed()
    labelsPushed.skip = labelsPushed.own = ''
    contourEmpty = true
    addGridLayers()
    pushGeometry()
    pushStates(false)
    pushHighlights()
    updateContour()
    pushOverlay()
    pushEdited()
    mapReady.value = true
  })
  map.on('error', (e) => console.warn('map:', e.error?.message || e))
  wireInteraction()
  ;(window as any).__gridMap = map

  // theme / mode / geography → restyle
  effect(() => {
    const key = `${S.themeId.value}:${S.mode.value}:${withBasemap()}`
    if (!styleKey) { styleKey = key; return }
    if (key === styleKey) return
    styleKey = key
    mapReady.value = false
    map.setStyle(buildStyle())
  })
  // new network → geometry + camera (once the style is ready; style.load also pushes)
  // (the payload again for the same session, after an element was added or removed: the geometry, not the camera; a
  // copy with the same arrays, such as new cost models, draws nothing again)
  let lastNet: Network | null = null
  let lastFit = ''
  effect(() => {
    const net = S.network.value
    const ready = mapReady.value
    if (!net) return
    if (net.session !== lastFit) {
      const session = (lastFit = net.session)
      currentLoad = new Float32Array(net.branches.f.length)
      const [w, s, e, n] = net.case.bounds
      const fit = (room: number) => map.fitBounds([[w, s], [e, n]],
        { padding: { top: 80 + room, bottom: 40, left: S.panelOpen.peek() ? 440 : 100, right: 60 }, duration: 0 })
      const room = noticeRoom()
      fit(room)
      // this case's notice bar renders after this effect: once it has, fit again with its room, unless the case changed
      // or the camera moved in between (a fly to a deep-linked element, say)
      const camera = () => `${map.getCenter().lng},${map.getCenter().lat},${map.getZoom()}`
      const at = camera()
      requestAnimationFrame(() => {
        if (lastFit === session && camera() === at && noticeRoom() !== room) fit(noticeRoom())
      })
    }
    if (!ready || (lastNet && net.session === lastNet.session && net.branches === lastNet.branches && net.buses === lastNet.buses)) return
    lastNet = net
    pushGeometry(); pushStates(false); pushHighlights(); pushEdited(); updateContour()
  })
  // results / modes / selections → feature state
  // (untracked: the push reads many signals, but only these should trigger the 15k-feature update)
  effect(() => {
    void S.result.value; void S.opf.value; void S.ptdf.value; void S.colorMode.value
    void S.wstate.value; void override.value; void S.solveMode.value
    void S.busValues.value; void S.activeTool.value
    for (const p of providers()) p.watchState?.()
    if (mapReady.value) untracked(() => pushStates(true))
  })
  // selections and highlights live in small sources of their own: changing them touches no other feature
  effect(() => {
    void S.selection.value; void S.ctg.value; void S.ctgSelected.value; void S.transferEnds.value; void S.activeTool.value
    void S.colorMode.value; void S.opf.value; void S.ptdf.value; void S.branchHighlight.value; void S.scopfPair.value
    void S.pairHighlight.value
    for (const p of providers()) p.watchHighlights?.()
    if (mapReady.value) untracked(pushHighlights)
  })
  effect(() => {
    void S.contour.value; void S.result.value; void S.opf.value; void S.busValues.value; void S.hostingMap.value; void S.activeTool.value
    if (mapReady.value) updateContour()
  })
  effect(() => {
    void S.overlay.value; void S.activeTool.value
    if (mapReady.value) untracked(pushOverlay)
  })
  effect(() => {
    void S.editedMarks.value
    if (mapReady.value) untracked(pushEdited)
  })
  effect(() => {
    for (const p of providers()) p.watchGeometry?.()
    if (mapReady.peek()) untracked(() => { pushGeometry(); pushStates(false); pushHighlights(); updateContour() })
  })
  effect(() => {
    // a full-screen page covers the map: stop the particle loop (it repaints every frame) until it is back
    flow.running = S.animate.value && view.value === 'network'
    flow.visible = true
    map.triggerRepaint()
  })
  effect(() => {
    const show = S.showLabels.value
    if (mapReady.value) for (const id of ['sub-label', 'sub-sel-label']) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', show ? 'visible' : 'none')
  })
}

export function getMap() { return map }

export function unrated(): boolean {
  const net = S.network.value
  return !!net && net.branches.rate.every((r) => !r)
}

/** What each branch's Δ since last edit is a share of (0: not coloured): its rating, or on a case without ratings the
 * largest flow before the edit, as the loading view does. Each branch's own flow would make a near-idle branch's small
 * change read as a large one, and leave a branch that started at zero with no share at all. */
export function deltaScale(rate: number[], baseP: (number | null)[]): number[] {
  if (!rate.every((r) => !r)) return rate
  let mx = 1
  for (const p of baseP) if (p != null) mx = Math.max(mx, Math.abs(p))
  return rate.map(() => mx)
}

// ---- layers ------------------------------------------------------------------------------------------
function widthExpr(scaleByLoad: boolean): any {
  const { t } = palette()
  // wider with loading, with a step at 100%: an overload reads by width as well as colour (some themes' 90% and 100%
  // colours are close under colour-vision deficiency)
  const f = scaleByLoad ? ['interpolate', ['linear'], ['coalesce', ['feature-state', 'load'], 0], 0, 0.8, 99.9, 1.3, 100, 1.7, 140, 2.1] : 1
  const stop = (z: number) => ['*', ['match', ['get', 'cls'], 0, t.widths[z][0], 1, t.widths[z][1], 2, t.widths[z][2], 3, t.widths[z][3], 4, t.widths[z][4], 5, t.widths[z][5], t.widths[z][6]], f]
  return ['interpolate', ['exponential', 1.4], ['zoom'], 5, stop(5), 9, stop(9), 13, stop(13)]
}

function lineColorExpr(): any {
  const { m, g } = palette()
  const cm = S.colorMode.value
  const off = g.out
  if (cm === 'kv') {
    return ['match', ['get', 'cls'], ...CLASS_KEYS.flatMap((k, i) => [i, m.volt[k]]), m.volt.dist]
  }
  const reg = colorModes.get(cm)?.line // a registered colouring's own expression
  if (reg) return reg({ g, m })
  if (cm === 'ptdf') {
    const r = g.sens
    return ['interpolate', ['linear'], ['coalesce', ['feature-state', 'pt'], 0], 0, mix(r[0], m.base.land, 0.2), 0.02, r[1], 0.15, r[2], 0.4, r[3], 0.7, r[4], 1, r[5]]
  }
  if (cm === 'delta') {
    const mid = g.load[0]
    return ['interpolate', ['linear'], ['coalesce', ['feature-state', 'd'], 0], -25, g.neg, -2, mix(mid, g.neg, 0.25), 0, mid, 2, mix(mid, g.pos, 0.25), 25, g.pos]
  }
  if (cm === 'price') {
    // binding constraints carry the colour; everything else recedes to the loading ramp's floor
    return ['case', ['>', ['coalesce', ['feature-state', 'mu'], 0], 0], g.hl,
      ['interpolate', ['linear'], ['coalesce', ['feature-state', 'load'], 0], 0, g.load[0], 90, mix(g.load[0], g.load[3], 0.5), 100, g.load[4], 120, g.load[5]]]
  }
  void off
  return ['interpolate', ['linear'], ['coalesce', ['feature-state', 'load'], 0], ...LOAD_STOPS.flatMap((s, i) => [s, g.load[i]])]
}

function busColorExpr(): any {
  const { g } = palette()
  const bv = S.busValues.value
  const cm = S.colorMode.value
  if (bv && (cm === 'price' || colorModes.get(cm)?.bus)) {
    if (bv.diverging) {
      // diverging around zero: negative → neg, zero → bus fill, positive → pos
      return ['case', ['<', ['coalesce', ['feature-state', 'p'], 0.5], 0], g.busFill,
        ['interpolate', ['linear'], ['coalesce', ['feature-state', 'p'], 0.5], 0, g.neg, 0.38, mix(g.neg, g.busFill, 0.6), 0.5, g.busFill,
          0.62, mix(g.pos, g.busFill, 0.6), 1, g.pos]]
    }
    const r = g.price
    // a bus without a price (p < 0: not matched, not published) stays neutral
    return ['case', ['<', ['coalesce', ['feature-state', 'p'], 0.5], 0], g.busFill,
      ['interpolate', ['linear'], ['coalesce', ['feature-state', 'p'], 0.5], 0, r[0], 0.25, r[1], 0.5, r[2], 0.75, r[3], 1, r[4]]]
  }
  if (S.result.value?.mode === 'ac') {
    return ['case', ['==', ['coalesce', ['feature-state', 'live'], 1], 0], g.out,
      ['interpolate', ['linear'], ['coalesce', ['feature-state', 'v'], 1], ...VOLT_STOPS.flatMap((s, i) => [s, i === 2 ? g.busFill : g.volt[i]])]]
  }
  return g.busFill
}

// Which stations the station label layer names: every one from zoom 9, the 300 kV and up from 6.6.
const SUB_LABEL_FILTER: any = ['any', ['>=', ['zoom'], 9], ['all', ['>=', ['zoom'], 6.6], ['>=', ['get', 'kv'], 300]]]

function addGridLayers() {
  const { t, m, g } = palette()
  const dark = S.mode.value === 'dark'
  const empty = { type: 'FeatureCollection', features: [] } as any
  map.addSource('branches', { type: 'geojson', data: empty, promoteId: 'k' } as any)
  map.addSource('subs', { type: 'geojson', data: empty, promoteId: 's' } as any)
  map.addSource('contour', { type: 'geojson', data: empty } as any)
  map.addSource('out', { type: 'geojson', data: empty } as any)
  map.addSource('marks', { type: 'geojson', data: empty } as any)
  map.addSource('hl', { type: 'geojson', data: empty } as any)
  map.addSource('hover', { type: 'geojson', data: empty } as any)
  map.addSource('subhl', { type: 'geojson', data: empty } as any)
  map.addSource('overlay', { type: 'geojson', data: empty } as any)
  map.addSource('edited', { type: 'geojson', data: empty } as any)
  map.addSource('sel-label', { type: 'geojson', data: empty } as any)

  map.addLayer({ id: 'contour-fill', type: 'fill', source: 'contour',
    paint: { 'fill-color': ['get', 'c'], 'fill-opacity': dark ? 0.34 : 0.42, 'fill-antialias': false } } as any)
  map.addLayer({ id: 'contour-line', type: 'line', source: 'contour',
    paint: { 'line-color': ['get', 'c'], 'line-width': 0.6, 'line-opacity': dark ? 0.55 : 0.7 } } as any)
  for (const l of placeLabelLayers(t, m, withBasemap())) map.addLayer(l)

  const offset = ['interpolate', ['linear'], ['zoom'], 5, ['*', ['get', 'off'], 1.6], 10, ['*', ['get', 'off'], 3.5], 14, ['*', ['get', 'off'], 7]]
  if (t.casing) {
    map.addLayer({ id: 'branch-casing', type: 'line', source: 'branches', layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': ['get', 'cls'] },
      paint: { 'line-color': m.base.land, 'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, ['+', ['match', ['get', 'cls'], 4, 2.0, 1.1], 0.9], 13, ['+', ['match', ['get', 'cls'], 4, 8, 5], 2.5]],
        'line-opacity': 0.8, 'line-offset': offset } } as any)
  }
  if (t.glow) {
    map.addLayer({ id: 'branch-glow', type: 'line', source: 'branches', layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': lineColorExpr(), 'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, ['match', ['get', 'cls'], 4, 7, 3], 9, ['match', ['get', 'cls'], 4, 14, 7], 13, ['match', ['get', 'cls'], 4, 26, 14]],
        'line-blur': ['interpolate', ['linear'], ['zoom'], 5, 4, 13, 12], 'line-opacity': dark ? 0.4 : 0.16, 'line-offset': offset } } as any)
  }
  // a provider's own layers (under the highlights): a halo on some branches, say
  for (const p of providers()) for (const l of p.layers?.({ g, m }, offset) ?? []) map.addLayer(l as any)
  map.addLayer({ id: 'branch-hl', type: 'line', source: 'hl', layout: { 'line-cap': 'round', 'line-join': 'round' },
    paint: {
      'line-color': ['match', ['get', 'hl'], 1, g.load[5], 2, g.sel, g.hl],
      'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 7, 9, 12, 13, 22],
      'line-blur': ['interpolate', ['linear'], ['zoom'], 5, 3, 13, 8],
      'line-opacity': ['match', ['get', 'hl'], 2, 0.55, 0.75],
      'line-offset': offset,
    } } as any)
  map.addLayer({ id: 'branch-hover', type: 'line', source: 'hover', layout: { 'line-cap': 'round' },
    paint: { 'line-color': g.sel, 'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 4, 13, 12],
      'line-opacity': 0.28, 'line-offset': offset } } as any)
  map.addLayer({ id: 'branch-edited', type: 'line', source: 'edited', filter: ['==', ['geometry-type'], 'LineString'],
    layout: { 'line-cap': 'butt', 'line-join': 'round' },
    paint: { 'line-color': g.edit, 'line-width': ['interpolate', ['linear'], ['zoom'], 5, 1.1, 13, 2],
      'line-gap-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 3, 9, 6, 13, 11], 'line-offset': offset, 'line-opacity': 0.95 } } as any)
  // an element an edit added (the Build tool) in the theme's `user` colour: a dashed casing on the branch, a ring on its
  // station (the station layer's `sub-user`, below)
  map.addLayer({ id: 'branch-user', type: 'line', source: 'branches', filter: ['==', ['get', 'user'], 1],
    layout: { 'line-cap': 'butt', 'line-join': 'round' },
    paint: { 'line-color': g.user, 'line-width': ['interpolate', ['linear'], ['zoom'], 5, 1.2, 13, 2.2], 'line-dasharray': [2, 1.4],
      'line-gap-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 3.5, 9, 7, 13, 12], 'line-offset': offset, 'line-opacity': 0.95 } } as any)
  map.addLayer({ id: 'branch-out', type: 'line', source: 'out', layout: { 'line-cap': 'butt' },
    paint: { 'line-color': g.out, 'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 1.2, 13, 3.5], 'line-dasharray': [1.2, 1.6], 'line-opacity': 0.95 } } as any)
  map.addLayer({ id: 'branch', type: 'line', source: 'branches', filter: ['all', ['==', ['get', 'on0'], 1], ['!=', ['get', 'dash'], 1]],
    layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': ['get', 'cls'] },
    paint: {
      'line-color': lineColorExpr(),
      'line-width': widthExpr(true),
      'line-offset': offset,
      'line-opacity': ['interpolate', ['linear'], ['zoom'],
        4, ['case', ['==', ['coalesce', ['feature-state', 'on'], 1], 0], 0, ['match', ['get', 'cls'], 4, 1, 0.6]],
        7, ['case', ['==', ['coalesce', ['feature-state', 'on'], 1], 0], 0, ['match', ['get', 'cls'], 4, 1, 0.9]],
        9, ['case', ['==', ['coalesce', ['feature-state', 'on'], 1], 0], 0, 1]],
    } } as any)
  map.addLayer({ id: 'branch-dash', type: 'line', source: 'branches', filter: ['==', ['get', 'dash'], 1],
    layout: { 'line-cap': 'butt' },
    paint: { 'line-color': lineColorExpr(), 'line-width': ['interpolate', ['exponential', 1.4], ['zoom'], 5, 1.1, 13, 3.2],
      'line-dasharray': [2, 1.6], 'line-offset': offset, 'line-opacity': 0.9 } } as any)
  map.addLayer({ id: 'branch-hit', type: 'line', source: 'branches', paint: { 'line-color': '#000', 'line-opacity': 0, 'line-width': 12, 'line-offset': offset } } as any)
  // A diffed restyle (setStyle) keeps custom layers, since no style JSON describes them, then fires style.load: take
  // the old flow layer out so it is added once, here, above the branches and below the substations.
  if (map.getLayer(flow.id)) map.removeLayer(flow.id)
  map.addLayer(flow as any)
  flow.setColor(g.flow, g.flowAlpha)

  if (t.glow) {
    map.addLayer({ id: 'sub-glow', type: 'circle', source: 'subs', filter: ['>=', ['get', 'kv'], 300],
      paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 4, 9, 12, 13, 22], 'circle-color': m.volt.v345, 'circle-blur': 1, 'circle-opacity': dark ? 0.35 : 0.16 } } as any)
  }
  const big = (S.network.value?.case.buses ?? 2000) < 600 ? 1.9 : 1
  const subRadius = ['interpolate', ['linear'], ['zoom'],
    4, ['match', ['get', 'cls'], 4, 1.8 * big, 2, 0.8 * big, 1.2 * big],
    7, ['match', ['get', 'cls'], 4, 3.4 * big, 2, 1.8 * big, 2.2 * big],
    10, ['match', ['get', 'cls'], 4, 6 * big, 2, 3.8 * big, 4 * big],
    14, ['match', ['get', 'cls'], 4, 10, 7]]
  map.addLayer({ id: 'sub', type: 'circle', source: 'subs',
    paint: {
      'circle-radius': subRadius,
      'circle-color': ['case', ['==', ['get', 'up'], 0], m.base.land, busColorExpr()],
      'circle-stroke-color': ['case', ['==', ['get', 'up'], 0], g.out, ['==', ['get', 'gen'], 1], m.base.land, ['match', ['get', 'cls'], ...CLASS_KEYS.flatMap((k, i) => [i, m.volt[k]]), m.volt.dist]],
      'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 0.6, 10, 1.6],
      'circle-opacity': ['interpolate', ['linear'], ['zoom'], 4, ['match', ['get', 'cls'], 4, 1, 0.55], 7, 1],
      'circle-stroke-opacity': ['interpolate', ['linear'], ['zoom'], 4, ['match', ['get', 'cls'], 4, 1, 0.4], 7, 1],
    } } as any)
  map.addLayer({ id: 'sub-user', type: 'circle', source: 'subs', filter: ['==', ['get', 'user'], 1],
    paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 5 * big, 10, 8.5 * big, 14, 14], 'circle-color': 'rgba(0,0,0,0)',
      'circle-stroke-color': g.user, 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 4, 1.4, 10, 2.2] } } as any)
  map.addLayer({ id: 'sub-edited', type: 'circle', source: 'edited', filter: ['==', ['geometry-type'], 'Point'],
    paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 2.4, 10, 3.6, 14, 4.6], 'circle-color': g.edit,
      'circle-stroke-color': m.base.land, 'circle-stroke-width': 1,
      'circle-translate': ['interpolate', ['linear'], ['zoom'], 4, ['literal', [3.5, -3.5]], 10, ['literal', [7, -7]], 14, ['literal', [10, -10]]] } } as any)
  map.addLayer({ id: 'sub-hl', type: 'circle', source: 'subhl',
    paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 6, 10, 12, 14, 18],
      'circle-color': 'rgba(0,0,0,0)',
      'circle-stroke-color': ['match', ['get', 'hl'], 1, g.load[5], 2, g.sel, 3, g.hl, 5, g.pos, 6, g.neg, 'rgba(0,0,0,0)'],
      'circle-stroke-width': 2.2,
    } } as any)
  // a tool's own points (S.overlay), each drawn as its role's registered style (ext/providers.ts registerOverlayRole)
  const roles = overlayRoles.all()
  const byRole = (f: (r: (typeof roles)[number]) => unknown, none: unknown): any =>
    roles.length ? ['match', ['get', 'role'], ...roles.flatMap((r) => [r.id, f(r) ?? none]), none] : none
  const pal = { g, m }
  const roleColor = byRole((r) => r.stroke(pal), g.hl)
  map.addLayer({ id: 'overlay-link', type: 'line', source: 'overlay', filter: ['==', ['geometry-type'], 'LineString'],
    paint: { 'line-color': g.sel, 'line-width': 1.6, 'line-dasharray': [2, 2], 'line-opacity': 0.85 } } as any)
  map.addLayer({ id: 'overlay-pt', type: 'circle', source: 'overlay', filter: ['==', ['geometry-type'], 'Point'],
    paint: {
      'circle-radius': byRole((r) => r.radius, 7),
      'circle-color': byRole((r) => r.fill?.(pal), 'rgba(0,0,0,0)'),
      'circle-opacity': byRole((r) => r.fillOpacity, 0.3),
      'circle-stroke-color': roleColor,
      'circle-stroke-width': byRole((r) => r.strokeWidth, 2.2),
    } } as any)
  map.addLayer({ id: 'overlay-label', type: 'symbol', source: 'overlay', filter: ['has', 'n'],
    layout: { 'text-field': ['get', 'n'], 'text-font': [t.font.bold], 'text-size': byRole((r) => r.textSize, 12),
      'text-offset': [0, -1.35], 'text-allow-overlap': true },
    paint: { 'text-color': roleColor, 'text-halo-color': m.halo, 'text-halo-width': 2 } } as any)
  map.addLayer({ id: 'marks', type: 'symbol', source: 'marks',
    layout: { 'text-field': ['get', 'label'], 'text-font': [t.font.bold], 'text-size': 12, 'text-offset': [0, -1.4], 'text-allow-overlap': true },
    paint: { 'text-color': ['get', 'color'], 'text-halo-color': m.halo, 'text-halo-width': 2 } } as any)
  const labelLayout = { 'text-field': ['get', 'name'], 'text-font': [t.font.reg], 'text-size': ['interpolate', ['linear'], ['zoom'], 6.5, 10, 12, 12.5],
    'text-anchor': 'left', 'text-offset': [0.8, 0], visibility: S.showLabels.value ? 'visible' : 'none',
    ...(t.id === 'transit' ? { 'text-transform': 'uppercase', 'text-letter-spacing': 0.04 } : {}) }
  const labelPaint = { 'text-color': m.label, 'text-halo-color': m.halo, 'text-halo-width': 1.4, 'text-opacity': 0.9 }
  map.addLayer({ id: 'sub-label', type: 'symbol', source: 'subs', filter: SUB_LABEL_FILTER,
    layout: { ...labelLayout, 'text-optional': true, 'symbol-sort-key': ['-', 1000, ['get', 'kv']], 'text-padding': 4 },
    paint: labelPaint } as any)
  // the selected station's name at any zoom (a found station opens at 8.5, where only 300 kV and up are named), above
  // the rest so they make way for it (pushLabels)
  map.addLayer({ id: 'sub-sel-label', type: 'symbol', source: 'sel-label',
    layout: { ...labelLayout, 'text-offset': [1.2, 0], 'text-allow-overlap': true }, paint: labelPaint } as any)
}

// ---- data -------------------------------------------------------------------------------------------
let hidden = new Uint8Array(0) // branches not drawn (an end at a station a provider has not placed)
let drawnSubs = new Set<number>() // the stations with a marker
let starts: Float32Array<ArrayBufferLike> = new Float32Array(0)
let ends: Float32Array<ArrayBufferLike> = new Float32Array(0)
// flow particles run on segments; a routed branch (a provider's `route`) contributes up to MAX_SEG of them
let segBranch: Int32Array<ArrayBufferLike> = new Int32Array(0)
const MAX_SEG = 6

function route(k: number, a: { lon: number; lat: number }, b: { lon: number; lat: number }): number[][] {
  // a is the from-end station, b the to-end; the stored route is oriented, then pinned to both markers
  const net = S.network.value
  const path = net ? first((p) => p.route?.(net, k)) : null
  if (!path || path.length < 3) return [[a.lon, a.lat], [b.lon, b.lat]]
  const d0 = Math.hypot(path[0][0] - a.lon, path[0][1] - a.lat)
  const d1 = Math.hypot(path[path.length - 1][0] - a.lon, path[path.length - 1][1] - a.lat)
  const mid = (d0 <= d1 ? path : [...path].reverse()).slice(1, -1)
  return [[a.lon, a.lat], ...mid, [b.lon, b.lat]]
}

function pushGeometry() {
  const net = S.network.value
  const tp = S.topo.value
  if (!net || !tp || !map.getSource('branches')) return
  forgetPushed() // new features: every state goes again
  const nl = net.branches.f.length
  const st: number[] = [], en: number[] = [], sb_: number[] = []
  hidden = new Uint8Array(nl)
  const features: any[] = []
  const placed = (sub: number) => placedAt(net, tp.subs[sub].key)
  const showAll = providers().some((p) => p.revealUnplaced?.())
  const dashed = (k: number) => providers().some((p) => p.dashed?.(net, k))
  const props = (k: number) => Object.assign({}, ...providers().map((p) => p.branchProps?.(net, k) ?? {}))
  for (const k of tp.drawn) {
    const sa = tp.busSub[net.branches.f[k]], sb = tp.busSub[net.branches.t[k]]
    const a = tp.subs[sa]
    const b = tp.subs[sb]
    const up = placed(sa) && placed(sb)
    const coords = route(k, a, b)
    // particles: the route thinned to at most MAX_SEG straight runs
    const step = Math.max(1, Math.ceil((coords.length - 1) / MAX_SEG))
    const pts = coords.filter((_, i) => i % step === 0 || i === coords.length - 1)
    for (let i = 0; i + 1 < pts.length; i++) {
      st.push(...toMercator(pts[i][0], pts[i][1])); en.push(...toMercator(pts[i + 1][0], pts[i + 1][1])); sb_.push(k)
    }
    if (!up && !showAll) { hidden[k] = 1; continue }
    const dash = dashed(k) ? 1 : 0
    const user = net.branches.user?.[k] ? 1 : 0
    features.push({ type: 'Feature', properties: { ...props(k), k, cls: kvClass(net.branches.kv[k]), off: tp.offset[k], on0: 1, dash, up: up ? 1 : 0, user },
      geometry: { type: 'LineString', coordinates: coords } })
  }
  starts = Float32Array.from(st)
  ends = Float32Array.from(en)
  segBranch = Int32Array.from(sb_)
  const lines = map.getSource('branches') as any
  // the case's credit goes with its lines: the attribution control reads the source's again once this data has loaded
  lines.attribution = attributionHtml(net.case.attribution)
  lines.setData({ type: 'FeatureCollection', features })
  const genAt = new Set(net.gens.bus.map((b) => tp.busSub[b]))
  // stations that hold an element an edit added: a bus, a unit or a load
  const userAt = new Set<number>()
  net.buses.user?.forEach((u, b) => { if (u) userAt.add(tp.busSub[b]) })
  net.gens.user?.forEach((u, g) => { if (u) userAt.add(tp.busSub[net.gens.bus[g]]) })
  net.loads?.user.forEach((u, l) => { if (u) userAt.add(tp.busSub[net.loads!.bus[l]]) })
  // a station a provider hides (a pure line junction, say) carries no marker
  const junction = (s: { buses: number[] }) => providers().some((p) => p.hidden?.(net, s.buses))
  const subs = tp.subs.filter((s) => (showAll || placed(s.idx)) && !junction(s)).map((s) => ({ type: 'Feature',
    properties: { s: s.idx, kv: s.kv, cls: kvClass(s.kv), name: s.name, gen: genAt.has(s.idx) ? 1 : 0, up: placed(s.idx) ? 1 : 0, user: userAt.has(s.idx) ? 1 : 0 },
    geometry: { type: 'Point', coordinates: [s.lon, s.lat] } }))
  drawnSubs = new Set(subs.map((f) => f.properties.s))
  ;(map.getSource('subs') as any).setData({ type: 'FeatureCollection', features: subs })
}

// The flows on the map: a post-contingency view (override), a provider's that comes before the OPF's (a time-series
// hour), the OPF's while it colours the map, a provider's after it, then the solution's.
function flowsAndLoading(): { p: ArrayLike<number>; loading: ArrayLike<number | null> } | null {
  const ov = override.value
  if (ov) return ov
  const early = first((p) => p.flows?.(), true)
  if (early) return early
  if (S.colorMode.value === 'price' && S.opf.value) return S.opf.value.branch as any
  const late = first((p) => p.flows?.(), false)
  if (late) return late
  const r = S.result.value
  return r ? (r.branch as any) : null
}

// The geometry of a drawn branch (a provider's route, if any), for the small highlight sources.
function branchFeature(k: number, props: Record<string, number>): any {
  const net = S.network.value!
  const tp = S.topo.value!
  return { type: 'Feature', properties: { k, cls: kvClass(net.branches.kv[k]), off: tp.offset[k], ...props },
    geometry: { type: 'LineString', coordinates: route(k, tp.subs[tp.busSub[net.branches.f[k]]], tp.subs[tp.busSub[net.branches.t[k]]]) } }
}

// The feature state last pushed for each branch and substation, by key: a push sets only the features whose state
// changed, since each setFeatureState costs the same whether or not a value moved (15k branches on the largest cases). Keys a
// push leaves out keep their value, in MapLibre (setFeatureState merges) and here alike. Cleared whenever the sources
// are rebuilt (a new style, new geometry), which drops MapLibre's own feature states.
type Pushed = Record<string, unknown>[]
let pushedBranch: Pushed = []
let pushedSub: Pushed = []

function forgetPushed() {
  pushedBranch = []
  pushedSub = []
}

/** Record `state` as pushed for feature `id`; true if any of its values differs from the last push. */
function changed(cache: Pushed, id: number, state: Record<string, unknown>): boolean {
  const was = cache[id] ?? (cache[id] = {})
  let diff = false
  for (const key in state) {
    if (!(key in was) || !Object.is(was[key], state[key])) diff = true
    was[key] = state[key]
  }
  return diff
}

function pushStates(animated: boolean) {
  const net = S.network.value
  const tp = S.topo.value
  const st = S.wstate.value
  if (!net || !tp || !map.getSource('branches')) return
  map.setPaintProperty('branch', 'line-color', lineColorExpr())
  if (map.getLayer('branch-glow')) map.setPaintProperty('branch-glow', 'line-color', lineColorExpr())
  map.setPaintProperty('sub', 'circle-color', busColorExpr())
  const fl = flowsAndLoading()
  const nl = net.branches.f.length
  const target = new Float32Array(nl)
  if (fl && unrated()) {
    // No ratings in the case (IEEE test systems): show flow as a share of the largest flow instead.
    let mx = 1
    for (let k = 0; k < nl; k++) mx = Math.max(mx, Math.abs(Number(fl.p[k] ?? 0)))
    for (let k = 0; k < nl; k++) target[k] = (Math.abs(Number(fl.p[k] ?? 0)) / mx) * 100
  } else if (fl) for (let k = 0; k < nl; k++) target[k] = Number(fl.loading[k] ?? 0)
  const delta = first((p) => p.delta?.(net)) // a provider's Δ colouring (a what-if) instead of the last solve's
  // PTDF magnitudes normalized to the strongest branch; OPF shadow prices; Δ since last edit (% of deltaScale)
  const pt = S.ptdf.value
  const ptMax = pt ? Math.max(pt.max_abs, 1e-6) : 1
  const mu = first((p) => p.mu?.(), true) ?? S.opf.value?.branch.mu ?? first((p) => p.mu?.(), false) ?? undefined
  const base = S.baseline.value
  const cur = S.result.value
  const outFeatures: any[] = []
  const dScale = base && cur ? deltaScale(net.branches.rate, base.branch.p) : null
  for (const k of tp.drawn) {
    const on = st ? st.branch_on[k] === 1 : true
    if (!on) outFeatures.push(branchFeature(k, {}))
    let d = 0
    if (delta) d = delta(k)
    else if (dScale && dScale[k] > 0 && base!.branch.p[k] != null && cur!.branch.p[k] != null) {
      d = ((Math.abs(cur!.branch.p[k]) - Math.abs(base!.branch.p[k])) / dScale[k]) * 100
    }
    const fs = { on: on ? 1 : 0, pt: pt ? Math.abs(pt.ptdf[k]) / ptMax : 0, mu: mu ? Math.abs(mu[k]) : 0, d }
    if (changed(pushedBranch, k, fs)) map.setFeatureState({ source: 'branches', id: k }, fs)
  }
  ;(map.getSource('out') as any).setData({ type: 'FeatureCollection', features: outFeatures })
  // bus colours: highest-voltage bus of each substation
  const vm = S.result.value?.bus.vm
  const live = S.result.value?.bus.live
  const sv = subValues()
  for (const s of tp.subs) {
    let best = s.buses[0]
    for (const b of s.buses) if (net.buses.kv[b] > net.buses.kv[best]) best = b
    const state: any = { live: live ? live[best] : 1 }
    if (vm) state.v = vm[best]
    if (sv) state.p = isFinite(sv.values[s.idx]) ? sv.norm(sv.values[s.idx]) : -1
    if (changed(pushedSub, s.idx, state)) map.setFeatureState({ source: 'subs', id: s.idx }, state)
  }
  // flows → particles (PTDF view animates the incremental transfer instead)
  let mw: Float32Array<ArrayBufferLike>
  if (S.colorMode.value === 'ptdf' && pt) {
    mw = Float32Array.from(pt.ptdf, (v) => v * 600)
  } else {
    mw = new Float32Array(nl)
    if (fl) for (let k = 0; k < nl; k++) mw[k] = st && st.branch_on[k] === 0 ? 0 : Number(fl.p[k] ?? 0)
  }
  for (let k = 0; k < nl; k++) if (tp.internal[k] || hidden[k]) mw[k] = 0
  const segMw = Float32Array.from(segBranch, (k) => mw[k])
  flow.setData({ starts, ends, mw: segMw, scale: net.case.buses > 1000 ? 700 : 250 })
  tweenLoading(target, animated)
}

// Highlight codes, branches: 1 warn (overload), 2 selected, 3 outage / binding, 4 limiting element;
// substations: 2 selected, 3 transfer end, 5 / 6 high / low voltage after an outage.
function pushHighlights() {
  const net = S.network.value
  const tp = S.topo.value
  if (!net || !tp || !map.getSource('hl')) return
  const hl = new Map<number, number>()
  const subHl = new Map<number, number>()
  const marks: any[] = []
  const { g } = palette()
  const ctg = S.ctg.value
  const ci = S.ctgSelected.value
  if (ctg && ci !== null && ctg.items[ci]) {
    const it = ctg.items[ci]
    // every branch the contingency opens (an imported list can open several, or none and trip units)
    for (const k of it.branches ?? [it.branch]) if (k >= 0) hl.set(k, 3)
    for (const gn of it.gens ?? []) subHl.set(tp.busSub[net.gens.bus[gn]], 3)
    const list = it.ac?.overloads?.length ? it.ac.overloads : it.dc.overloads
    for (const o of list) hl.set(o.branch, 1)
    for (const v of it.ac?.voltage ?? []) subHl.set(tp.busSub[v.bus], v.vm < v.limit ? 6 : 5)
  }
  if (S.colorMode.value === 'price' && S.opf.value && !providers().some((p) => p.hidesBinding?.())) {
    for (const b of S.opf.value.binding) if (!hl.has(b.branch)) hl.set(b.branch, 3)
  }
  for (const p of providers()) p.highlight?.(hl)
  const lim = S.ptdf.value?.limit
  if (S.colorMode.value === 'ptdf' && lim?.mw != null && lim.branch != null) hl.set(lim.branch, 4)
  const bh = S.branchHighlight.value
  if (bh && bh.tool === S.activeTool.value) for (const k of bh.branches) hl.set(k, 3)
  // a SCOPF pair: the contingency's elements in the highlight colour, the monitored element in the overload colour
  const ph = S.scopfPair.value
  if (ph && S.activeTool.value === 'opf') {
    for (const k of ph.outage) hl.set(k, 3)
    for (const k of ph.element) hl.set(k, 1)
  }
  const pr = S.pairHighlight.value
  if (pr && pr.tool === S.activeTool.value) {
    for (const k of pr.outage) hl.set(k, 3)
    for (const k of pr.element) hl.set(k, 1)
  }
  const sel = S.selection.value
  if (sel?.kind === 'branch') hl.set(sel.id, 2)
  if (sel?.kind === 'sub') subHl.set(sel.id, 2)
  const ends2 = S.transferEnds.value
  if (S.activeTool.value === 'transfer') {
    const mark = (e: any, color: string, label: string) => {
      if (!e) return
      if (e.kind === 'bus') {
        const s = tp.subs[tp.busSub[net.buses.id.indexOf(e.id)]]
        if (s) { subHl.set(s.idx, 3); marks.push({ type: 'Feature', properties: { label, color }, geometry: { type: 'Point', coordinates: [s.lon, s.lat] } }) }
      }
    }
    mark(ends2.source, g.pos, 'SOURCE')
    mark(ends2.sink, g.neg, 'SINK')
  }
  ;(map.getSource('marks') as any).setData({ type: 'FeatureCollection', features: marks })
  ;(map.getSource('hl') as any).setData({ type: 'FeatureCollection', features: [...hl].filter(([k]) => !hidden[k]).map(([k, h]) => branchFeature(k, { hl: h })) })
  ;(map.getSource('subhl') as any).setData({ type: 'FeatureCollection', features: [...subHl].map(([i, h]) => ({ type: 'Feature', properties: { hl: h },
    geometry: { type: 'Point', coordinates: [tp.subs[i].lon, tp.subs[i].lat] } })) })
  pushLabels()
}

// What the session's edits changed (S.editedMarks): each branch whose rating, impedance or tap an edit set, and a
// badge on each substation with an edited unit, load or bus load. Explained in the legend (ui/App.tsx).
function pushEdited() {
  const src = map.getSource('edited') as any
  const tp = S.topo.value
  if (!src || !tp) return
  const { branches, subs } = S.editedMarks.value
  src.setData({ type: 'FeatureCollection', features: [
    ...[...branches].filter((k) => !hidden[k] && k < tp.offset.length && !tp.internal[k]).map((k) => branchFeature(k, { edit: 1 })),
    ...[...subs].filter((i) => tp.subs[i]).map((i) => ({ type: 'Feature', properties: { edit: 1 }, geometry: { type: 'Point', coordinates: [tp.subs[i].lon, tp.subs[i].lat] } })),
  ] })
}

/** The active tool's overlay, while it is on the map. */
function shownOverlay() {
  const o = S.overlay.value
  return o && o.tool === S.activeTool.value && view.value === 'network' ? o : null
}

function pushOverlay() {
  const src = map.getSource('overlay') as any
  if (!src) return
  const o = shownOverlay()
  src.setData({ type: 'FeatureCollection', features: o ? [
    ...o.links.map((c) => ({ type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: c } })),
    ...o.points.map((p) => ({ type: 'Feature', properties: { role: p.role, ...(p.n ? { n: p.n } : {}) }, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } })),
  ] : [] })
  pushLabels()
}

// Station names beyond the label layer's own: the selected station is named at any zoom, in a layer of its own, and a
// station a tool's overlay already names (Build's Connect ends) is named only there, so no station reads twice.
function pushLabels() {
  const src = map.getSource('sel-label') as any
  const tp = S.topo.value
  if (!src || !tp || !map.getLayer('sub-label')) return
  const sel = S.selection.value
  const { skip, own } = stationLabels(tp.subs, shownOverlay()?.points ?? [], sel?.kind === 'sub' ? sel.id : null, drawnSubs)
  // pushHighlights runs on every N-1 progress update: a filter or source set again lays the labels out again, so each
  // is set only when it changes
  const skipKey = skip.join(',')
  if (skipKey !== labelsPushed.skip) {
    labelsPushed.skip = skipKey
    map.setFilter('sub-label', skip.length ? ['all', SUB_LABEL_FILTER, ['!', ['in', ['get', 's'], ['literal', skip]]]] : SUB_LABEL_FILTER)
  }
  const ownKey = own?.name ? `${own.name}@${own.lon},${own.lat}` : ''
  if (ownKey !== labelsPushed.own) {
    labelsPushed.own = ownKey
    src.setData({ type: 'FeatureCollection', features: own?.name ? [{ type: 'Feature', properties: { name: own.name },
      geometry: { type: 'Point', coordinates: [own.lon, own.lat] } }] : [] })
  }
}
// what pushLabels last set (a new style starts from the layer's own filter and an empty source: style.load resets it)
const labelsPushed = { skip: '', own: '' }

/** The stations the label layer leaves out (`skip`: those an overlay point names, and the selected one) and the
 * selected one it names in its own layer (`own`: drawn, and not named by the overlay). */
export function stationLabels<T extends { idx: number; lon: number; lat: number }>(subs: T[], points: { lon: number; lat: number; n?: string }[],
  selected: number | null, drawn: Set<number>): { skip: number[]; own: T | null } {
  const named = new Set(points.filter((p) => p.n).map((p) => `${p.lon},${p.lat}`))
  const skip = named.size ? subs.filter((s) => named.has(`${s.lon},${s.lat}`)).map((s) => s.idx) : []
  const own = selected != null && drawn.has(selected) && !skip.includes(selected) ? subs[selected] ?? null : null
  if (own) skip.push(own.idx)
  return { skip, own }
}

/** The room the case's notice bar takes under the top bar (its height and the gap above it, px; 0 without one): what
 * every fit adds to its top padding, so a network's northern edge never starts under the bar. */
export function noticeRoom(root: ParentNode = document): number {
  const bar = root.querySelector('.topbar'), note = root.querySelector('.case-notice')
  if (!bar || !note) return 0
  return Math.max(0, Math.ceil(note.getBoundingClientRect().bottom - bar.getBoundingClientRect().bottom))
}

// Fit the camera to a set of points (a tool's overlay), leaving room for the panels.
export function fitPoints(pts: { lon: number; lat: number }[], maxZoom = 11) {
  if (!map || !pts.length) return
  const lons = pts.map((p) => p.lon), lats = pts.map((p) => p.lat)
  const pad = 0.02
  map.fitBounds([[Math.min(...lons) - pad, Math.min(...lats) - pad], [Math.max(...lons) + pad, Math.max(...lats) + pad]],
    { padding: { top: 90 + noticeRoom(), bottom: 60, left: S.panelOpen.value ? 460 : 100, right: 80 }, maxZoom, duration: 700 })
}

function tweenLoading(target: Float32Array<ArrayBufferLike>, animated: boolean) {
  const tp = S.topo.value
  if (!tp) return
  cancelAnimationFrame(tweenRaf)
  if (currentLoad.length !== target.length) currentLoad = new Float32Array(target.length)
  // Start from what is on screen, so an interrupted tween never leaves branches at in-between values.
  const shown = currentLoad
  const from = shown.slice()
  const changed = tp.drawn.filter((k) => Math.abs(from[k] - target[k]) > 0.05)
  const set = (k: number, v: number) => { shown[k] = v; map.setFeatureState({ source: 'branches', id: k }, { load: v }) }
  if (!animated || changed.length > 2600) {
    for (const k of tp.drawn) set(k, target[k])
    return
  }
  const t0 = performance.now()
  const dur = 650
  const step = () => {
    const u = Math.min((performance.now() - t0) / dur, 1)
    const e = 1 - Math.pow(1 - u, 3)
    for (const k of changed) set(k, from[k] + (target[k] - from[k]) * e)
    if (u < 1) tweenRaf = requestAnimationFrame(step)
  }
  tweenRaf = requestAnimationFrame(step)
}

// Per-substation value of the bus colouring: the highest-voltage bus's LMP, or for a diverging kind (a residual, a
// shift factor) the station's most extreme bus. `norm` maps a value onto the 0-1 colour ramp.
export function subValues(): { values: number[]; kind: string; diverging: boolean; norm: (v: number) => number; scale: number } | null {
  const net = S.network.value
  const tp = S.topo.value
  const bv = S.busValues.value
  if (!net || !tp || !bv) return null
  const values = tp.subs.map((s) => {
    if (!bv.diverging) {
      // the highest-voltage bus that has a price
      let best = -1
      for (const b of s.buses) if (bv.v[b] != null && (best < 0 || net.buses.kv[b] > net.buses.kv[best])) best = b
      return best >= 0 ? bv.v[best]! : NaN
    }
    let ext = NaN
    for (const b of s.buses) { const v = bv.v[b]; if (v != null && !(Math.abs(v) <= Math.abs(ext))) ext = v }
    return ext
  })
  const fin = values.filter((v) => isFinite(v)).sort((a, b) => a - b)
  if (!fin.length) return null
  if (!bv.diverging) {
    const lo = fin[Math.floor(fin.length * 0.01)], hi = fin[Math.floor(fin.length * 0.99)]
    return { values, kind: bv.kind, diverging: false, scale: hi - lo, norm: (v) => (hi > lo ? Math.min(1, Math.max(0, (v - lo) / (hi - lo))) : 0.5) }
  }
  const absq = fin.map(Math.abs).sort((a, b) => a - b)
  const scale = Math.max(bv.minScale ?? 0.5, absq[Math.floor(absq.length * 0.995)] || 0)
  return { values, kind: bv.kind, diverging: true, scale, norm: (v) => Math.min(1, Math.max(0, 0.5 + v / (2 * scale))) }
}

export function contourValues(): { values: number[]; kind: string; diverging?: boolean } | null {
  const net = S.network.value
  const tp = S.topo.value
  if (!net || !tp) return null
  const kind = S.contour.value
  if (kind === 'none') return null
  if (kind === 'lmp' || contourModes.get(kind)) {
    // the LMP contour, or a registered one: a surface of the bus values of its own kind
    const sv = subValues()
    if (!sv || (kind !== 'lmp' && sv.kind !== kind)) return null
    // stations a provider has not placed carry no geography: keep them out of the surface
    return { values: sv.values.map((v, i) => (placedAt(net, tp.subs[i].key) ? v : NaN)), kind, diverging: sv.diverging }
  }
  if (kind === 'hosting') {
    // a station's best candidate bus: the most a site there can take (shown while the Hosting tool is open)
    const hm = S.hostingMap.value
    if (!hm || S.activeTool.value !== 'hosting') return null
    return { values: tp.subs.map((s) => s.buses.reduce((m, b) => (hm.values[b] != null && !(hm.values[b]! <= m) ? hm.values[b]! : m), NaN)), kind }
  }
  const vals: number[] = []
  for (const s of tp.subs) {
    let best = s.buses[0]
    for (const b of s.buses) if (net.buses.kv[b] > net.buses.kv[best]) best = b
    if (kind === 'voltage') vals.push(S.result.value?.bus.vm ? S.result.value.bus.vm[best] : NaN)
    else vals.push(S.result.value ? S.result.value.bus.va[best] : NaN)
  }
  return { values: vals, kind }
}

export const contourScale = signal<{ kind: string; thresholds: number[]; colors: string[] } | null>(null)

// Whether the contour source holds no bands: with the contour off, a result then costs nothing (an empty setData
// still makes MapLibre's worker re-tile the source). A new style starts with an empty source. `contourSeq` numbers the
// builds: only the latest one's bands are drawn, and turning the contour off drops any build still running.
let contourEmpty = true
let contourSeq = 0

function updateContour() {
  const src = map.getSource('contour') as any
  const net = S.network.value
  const tp = S.topo.value
  if (!src || !net || !tp) return
  const cv = contourValues()
  const seq = ++contourSeq
  if (!cv || cv.values.every((v) => !isFinite(v))) {
    if (!contourEmpty) src.setData({ type: 'FeatureCollection', features: [] })
    contourEmpty = true
    contourScale.value = null
    return
  }
  const { g } = palette()
  let thresholds: number[]
  let color: (v: number) => string
  if (cv.kind === 'voltage') {
    thresholds = [0.9, 0.94, 0.96, 0.98, 0.99, 1.0, 1.01, 1.02, 1.04, 1.06]
    const stops = VOLT_STOPS.map((s, i) => [s, g.volt[i]] as [number, string])
    color = (v) => rampColor(stops, v + 0.005)
  } else if (cv.kind === 'hosting') {
    // MW a site can take: fixed, readable steps up to the study cap; the price ramp reversed (scarce = hot)
    const cap = S.hostingMap.value?.max ?? 3000
    thresholds = [0, 50, 100, 200, 300, 500, 750, 1000, 1500, 2000, 3000, 5000].filter((x) => x < cap)
    thresholds[0] = -1e-6
    const r = [...g.price].reverse()
    const stops = r.map((c, i) => [i / (r.length - 1), c] as [number, string])
    const n = thresholds.length
    color = (v) => {
      let i = 0
      while (i + 1 < n && v >= thresholds[i + 1]) i++
      return rampColor(stops, i / Math.max(1, n - 1))
    }
  } else if (cv.diverging) {
    const { m } = palette()
    const sv = subValues()!
    const sc = sv.scale
    const n = 13
    thresholds = Array.from({ length: n }, (_, i) => -sc + (2 * sc * i) / (n - 1))
    thresholds[0] = -1e9
    const mid = m.base.land
    const stops: [number, string][] = [[-sc, g.neg], [-sc * 0.35, mix(g.neg, mid, 0.45)], [0, mid], [sc * 0.35, mix(g.pos, mid, 0.45)], [sc, g.pos]]
    color = (v) => rampColor(stops, v === -1e9 ? -sc : v + sc / (n - 1))
  } else {
    const finite = cv.values.filter((v) => isFinite(v)).sort((a, b) => a - b)
    const lo = finite[Math.floor(finite.length * 0.01)]
    const hi = finite[Math.floor(finite.length * 0.99)]
    const span = Math.max(hi - lo, 1e-3)
    const n = 12
    thresholds = Array.from({ length: n }, (_, i) => lo - 1e-6 + (span * i) / (n - 1))
    thresholds[0] = Math.min(thresholds[0], finite[0]) - 1e-6
    const r = cv.kind === 'lmp' ? g.price : g.sens.slice(1)
    const stops = r.map((c, i) => [lo + (span * i) / (r.length - 1), c] as [number, string])
    color = (v) => rampColor(stops, v + span / (2 * (n - 1)))
  }
  const [w, s, e, n] = net.case.bounds
  const kind = cv.kind
  void contourBands({
    lon: tp.subs.map((x) => x.lon), lat: tp.subs.map((x) => x.lat), value: cv.values, thresholds,
    bounds: [w, s, e, n], radiusKm: net.case.geo ? 60 : 45, cells: net.case.geo ? 300 : 180,
  }).then(({ fc, ms }) => {
    const live = map.getSource('contour') as any
    if (seq !== contourSeq || !live) return // a newer surface is on its way, or the contour was turned off
    for (const f of fc.features) f.properties!.c = color(f.properties!.v)
    live.setData(fc)
    contourEmpty = false
    contourScale.value = { kind, thresholds, colors: thresholds.map((t) => color(t)) }
    if (cv.diverging) contourScale.value.thresholds = thresholds.map((t, i) => (i === 0 ? thresholds[1] - (thresholds[2] - thresholds[1]) : t))
    ;(window as any).__contourMs = ms
  })
}

// ---- interaction ------------------------------------------------------------------------------------
export const clickHandler: { fn: (kind: 'branch' | 'sub' | 'none', id: number, at: { lon: number; lat: number; x: number; y: number }) => void } = { fn: () => {} }

function wireInteraction() {
  const pick = (e: maplibregl.MapMouseEvent) => {
    if (!map.getLayer('sub')) return null
    const box: [[number, number], [number, number]] = [[e.point.x - 6, e.point.y - 6], [e.point.x + 6, e.point.y + 6]]
    const subs = map.queryRenderedFeatures(box, { layers: ['sub'] })
    if (subs.length) return { kind: 'sub' as const, id: Number(subs[0].properties!.s) }
    const br = map.queryRenderedFeatures(box, { layers: ['branch-hit'] })
    if (br.length) {
      // closest by kV class priority: prefer higher voltage when stacked
      br.sort((a, b) => Number(b.properties!.cls) - Number(a.properties!.cls))
      return { kind: 'branch' as const, id: Number(br[0].properties!.k) }
    }
    return null
  }
  // the hovered branch is the only feature of its own source, so hovering re-uploads nothing else
  let hovBranch = -1
  const setHov = (k: number) => {
    const src = map.getSource('hover') as any
    if (k === hovBranch || !src || !S.network.value) return
    src.setData({ type: 'FeatureCollection', features: k >= 0 ? [branchFeature(k, {})] : [] })
    hovBranch = k
  }
  // one pick per frame, however fast the mouse events arrive
  let pending: maplibregl.MapMouseEvent | null = null
  map.on('mousemove', (e) => {
    if (!pending) requestAnimationFrame(() => {
      const ev = pending
      pending = null
      if (!ev) return // the pointer left the map before this frame (mouseout cleared it)
      const p = pick(ev)
      map.getCanvas().style.cursor = p ? 'pointer' : ''
      hover.value = p ? { x: ev.point.x, y: ev.point.y, ...p } : null
      setHov(p?.kind === 'branch' ? p.id : -1)
    })
    pending = e
  })
  map.on('styledata', () => { hovBranch = -1 })
  map.on('mouseout', () => { pending = null; hover.value = null; setHov(-1) })
  // Panels float over the canvas: leaving the canvas for a panel must clear the hover tooltip.
  window.addEventListener('pointermove', (e) => {
    if (hover.value && e.target !== map.getCanvas()) hover.value = null
  }, { passive: true })
  map.on('click', (e) => {
    const p = pick(e)
    clickHandler.fn(p ? p.kind : 'none', p ? p.id : -1, { lon: e.lngLat.lng, lat: e.lngLat.lat, x: e.point.x, y: e.point.y })
  })
}

export function flyToBranches(ids: number[], maxZoom = 9) {
  const net = S.network.value
  const tp = S.topo.value
  if (!net || !tp || !ids.length) return
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity
  for (const k of ids) for (const b of [net.branches.f[k], net.branches.t[k]]) {
    const sub = tp.subs[tp.busSub[b]]
    w = Math.min(w, sub.lon); e = Math.max(e, sub.lon); s = Math.min(s, sub.lat); n = Math.max(n, sub.lat)
  }
  const pad = 0.25
  map.fitBounds([[w - pad, s - pad], [e + pad, n + pad]], { padding: { top: 90 + noticeRoom(), bottom: 60, left: S.panelOpen.value ? 400 : 100, right: S.inspectorOpen.value && S.selection.value ? 400 : 100 }, maxZoom, duration: 900 })
}

export function fitAll() {
  const net = S.network.value
  if (!net) return
  const [w, s, e, n] = net.case.bounds
  map.fitBounds([[w, s], [e, n]], { padding: { top: 80 + noticeRoom(), bottom: 40, left: S.panelOpen.value ? 440 : 100, right: S.selection.value ? 380 : 60 }, duration: 700 })
}

export function flyToSub(idx: number) {
  const tp = S.topo.value
  if (!tp) return
  const s = tp.subs[idx]
  map.flyTo({ center: [s.lon, s.lat], zoom: Math.max(map.getZoom(), 8.5), duration: 900 })
}
