// Losses (markets.losses): marginal-loss factors ℓ per location against the area's reference (ℓ = −loss/energy, the
// median over the training intervals), drawn as a map layer where the node registry gives coordinates, and listed.
/* eslint-disable @typescript-eslint/no-explicit-any */
import * as maplibregl from 'maplibre-gl'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import { Protocol } from 'pmtiles'
import { useEffect, useRef, useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import * as S from '@chatlmp/store'
import { basemapLayers, placeLabelLayers } from '@chatlmp/themes/basemap'
import { mix, theme } from '@chatlmp/themes/themes'
import type { LossesDoc, LossRow, MarketInfo } from '../api'
import { Answered, Notes, money, Sections, Tile, useOp } from './common'

export function LossesPanel(props: { m: MarketInfo; day: string | null }) {
  const a = useOp<LossesDoc>('markets.losses', { market: props.m.id, day: props.day, limit: 5000 })
  return (
    <>
      <Answered a={a} what="Loss factors" loading="Reading the day's loss components…">
        {(d) => {
          const placed = d.locations.filter((r) => r.lon != null && r.lat != null && r.ell != null)
          const ells = d.locations.map((r) => r.ell).filter((x): x is number => x != null)
          return (
            <>
              <div class="tiles mk-tiles">
                <Tile label={`Loss factors on ${d.day}`} value={F.count(d.total)} sub={`locations from ${d.source}`} />
                <Tile label="ℓ range" value={ells.length ? `${F.signedPct(Math.min(...ells) * 100, 2)} … ${F.signedPct(Math.max(...ells) * 100, 2)}` : '—'}
                  sub={`against ${d.references.map((r) => `${r.area}: ${r.bus ?? r.weights ?? r.kind}`).join(', ')}`} />
                <Tile label="Held-out loss residual" value={money(d.heldout.median, d.currency, 4)} sub={`median; p99 ${money(d.heldout.p99, d.currency, 4)} over ${F.count(d.heldout.n)}`} />
                <Tile label="On the map" value={`${F.count(d.placed)} / ${F.count(d.total)}`} sub="placed by the node registry" />
              </div>
              <Notes notes={d.notes} />
              <div class="sb-grid">
                <Card title="Loss-factor map" aside="ℓ: red adds losses, blue relieves them">
                  {placed.length ? <LossMap rows={placed} /> : <p class="hint">No location has coordinates: the market's package gives no node registry with lon and lat.</p>}
                </Card>
                <Card title="Largest |ℓ|" aside="median, IQR over the training intervals">
                  <table class="ptbl mk-tbl">
                    <thead><tr><th>Location</th><th>Area</th><th>ℓ</th><th>IQR</th><th>n</th></tr></thead>
                    <tbody>{d.locations.slice(0, 40).map((r) => (
                      <tr><td>{r.location}</td><td>{r.area ?? '—'}</td><td><b>{F.signedPct(r.ell == null ? null : r.ell * 100, 2)}</b></td>
                        <td>{F.pct(r.iqr == null ? null : r.iqr * 100, 3)}</td><td>{r.n}</td></tr>
                    ))}</tbody>
                  </table>
                </Card>
              </div>
            </>
          )
        }}
      </Answered>
      <Sections panel="losses" />
    </>
  )
}

let protocolReady = false

/** The loss map's sites are OpenStreetMap substations' positions: the credit their licence (ODbL) asks for. */
export const LOSS_SITES_ATTRIBUTION =
  'Sites © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>, ODbL'

function palette() {
  const t = theme(S.themeId.value)
  const m = t.modes[S.mode.value]
  return { t, m, g: m.grid }
}

function style(): any {
  const { t, m } = palette()
  const base = S.basemap.value
  return {
    version: 8,
    glyphs: `${location.origin}/fonts/{fontstack}/{range}.pbf`,
    sources: base ? { basemap: { type: 'vector', url: `pmtiles://${location.origin}/tiles/basemap.pmtiles`,
      attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> · Protomaps' } } : {},
    layers: [...basemapLayers(t, m, S.mode.value === 'dark', base), ...placeLabelLayers(t, m, base)],
  }
}

function features(rows: LossRow[]) {
  const scale = Math.max(1e-4, ...rows.map((r) => Math.abs(r.ell ?? 0)))
  return { type: 'FeatureCollection', features: rows.map((r) => ({ type: 'Feature',
    properties: { id: r.location, ell: r.ell, q: 0.5 + (r.ell ?? 0) / scale / 2 },
    geometry: { type: 'Point', coordinates: [r.lon, r.lat] } })) } as any
}

/** A small map of its own (as the day-ahead page has): the core's basemap and one circle layer coloured by ℓ. */
export function LossMap(props: { rows: LossRow[] }) {
  const ref = useRef<HTMLDivElement>(null)
  const mapRef = useRef<maplibregl.Map | null>(null)
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null)
  const themeKey = `${S.themeId.value}:${S.mode.value}`
  const rowsRef = useRef(props.rows)
  rowsRef.current = props.rows

  function addLayer(map: maplibregl.Map) {
    const { g, m } = palette()
    // the sites are OpenStreetMap substations: their credit (ODbL) shows with the circles, with or without a basemap
    if (!map.getSource('mk-loss-src')) map.addSource('mk-loss-src', { type: 'geojson', data: features(rowsRef.current),
      attribution: LOSS_SITES_ATTRIBUTION } as any)
    if (map.getLayer('mk-loss')) return
    map.addLayer({ id: 'mk-loss', type: 'circle', source: 'mk-loss-src', paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 3, 3, 8, 6, 12, 9],
      'circle-color': ['interpolate', ['linear'], ['get', 'q'], 0, g.neg, 0.4, mix(g.neg, g.busFill, 0.6), 0.5, g.busFill, 0.6, mix(g.pos, g.busFill, 0.6), 1, g.pos],
      'circle-stroke-color': m.base.land, 'circle-stroke-width': 0.6, 'circle-opacity': 0.92 } } as any)
  }

  function fit(map: maplibregl.Map) {
    const xs = rowsRef.current
    if (!xs.length) return
    const lon = xs.map((r) => r.lon!), lat = xs.map((r) => r.lat!)
    map.fitBounds([[Math.min(...lon) - 0.5, Math.min(...lat) - 0.5], [Math.max(...lon) + 0.5, Math.max(...lat) + 0.5]], { padding: 16, duration: 0 })
  }

  useEffect(() => {
    if (!ref.current) return
    if (!protocolReady) {
      maplibregl.setWorkerUrl(workerUrl)
      maplibregl.addProtocol('pmtiles', new Protocol().tile)
      protocolReady = true
    }
    const map = new maplibregl.Map({ container: ref.current, style: style(), center: [-90, 38], zoom: 3.5, minZoom: 2, maxZoom: 13,
      attributionControl: { compact: true }, dragRotate: false, pitchWithRotate: false } as any)
    map.touchZoomRotate.disableRotation()
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right')
    map.on('style.load', () => { addLayer(map); fit(map) })
    map.on('mousemove', (e) => {
      const f = map.getLayer('mk-loss') ? map.queryRenderedFeatures(e.point, { layers: ['mk-loss'] })[0] : undefined
      if (!f) { setTip(null); map.getCanvas().style.cursor = ''; return }
      map.getCanvas().style.cursor = 'pointer'
      const p = f.properties as any
      setTip({ x: e.point.x, y: e.point.y, text: `${p.id} · ℓ ${F.signedPct(Number(p.ell) * 100, 2)}` })
    })
    map.on('mouseout', () => setTip(null))
    mapRef.current = map
    return () => { map.remove(); mapRef.current = null }
  }, [])

  useEffect(() => {
    const map = mapRef.current
    const src = map?.getSource('mk-loss-src') as maplibregl.GeoJSONSource | undefined
    if (map && src) { src.setData(features(props.rows)); fit(map) }
  }, [props.rows])

  const lastTheme = useRef(themeKey)
  useEffect(() => {
    const map = mapRef.current
    if (!map || lastTheme.current === themeKey) return
    lastTheme.current = themeKey
    map.setStyle(style())
  }, [themeKey])

  return (
    <div class="mk-map" ref={ref} aria-label="Loss-factor map">
      {tip && <div class="hc-tip" style={{ left: `${tip.x + 12}px`, top: `${tip.y + 12}px` }}><b>{tip.text}</b></div>}
    </div>
  )
}
