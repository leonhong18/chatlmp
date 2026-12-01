// Contour surfaces (PowerWorld-style voltage and LMP contours), computed in the browser.
//
// Bus values are spread onto a regular grid in Web-Mercator space with a Gaussian kernel (a smooth,
// local weighted average; spatial hashing keeps it linear in the number of buses), cells far from any
// bus are masked, and d3-contour turns the grid into nested isobands. The bands are GeoJSON polygons
// with their colour baked in, drawn by one MapLibre fill layer under the network. The build runs in a worker
// (`contourBands`, contour.worker.ts): at 7k stations it takes about half a second, off the main thread.
import { contours } from 'd3-contour'
import type { FeatureCollection } from 'geojson'

export interface ContourInput {
  lon: number[]
  lat: number[]
  value: number[]
  thresholds: number[]
  color?: (v: number) => string // each band's `c`; without it the caller colours the bands by `v`
  bounds: [number, number, number, number]
  radiusKm?: number
  cells?: number
}

const R = 6378137
const mx = (lon: number) => (R * lon * Math.PI) / 180
const my = (lat: number) => R * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360))
const ilon = (x: number) => (x / R) * (180 / Math.PI)
const ilat = (y: number) => (2 * Math.atan(Math.exp(y / R)) - Math.PI / 2) * (180 / Math.PI)

export function buildContours(inp: ContourInput): FeatureCollection {
  const [w, s, e, n] = inp.bounds
  const x0 = mx(w), x1 = mx(e), y0 = my(s), y1 = my(n)
  const cells = inp.cells ?? 220
  const aspect = (y1 - y0) / (x1 - x0)
  const nx = cells
  const ny = Math.max(16, Math.round(cells * aspect))
  const dx = (x1 - x0) / nx
  const dy = (y1 - y0) / ny
  // Mercator stretches distance by 1/cos(lat); scale the kernel at the case's mid-latitude.
  const k = 1 / Math.cos((((s + n) / 2) * Math.PI) / 180)
  const radius = (inp.radiusKm ?? 55) * 1000 * k
  const sigma = radius / 2
  const cut = radius * 1.6
  const pts: { x: number; y: number; v: number }[] = []
  for (let i = 0; i < inp.lon.length; i++) {
    const v = inp.value[i]
    if (v === null || v === undefined || !isFinite(v)) continue
    pts.push({ x: mx(inp.lon[i]), y: my(inp.lat[i]), v })
  }
  // spatial hash
  const cs = cut
  const hash = new Map<string, number[]>()
  pts.forEach((p, i) => {
    const key = `${Math.floor(p.x / cs)},${Math.floor(p.y / cs)}`
    const l = hash.get(key)
    if (l) l.push(i)
    else hash.set(key, [i])
  })
  const values = new Float64Array(nx * ny)
  // Masked cells sit just below the lowest band so d3-contour interpolates a chamfered edge rather than a
  // staircase along the grid.
  const minT = inp.thresholds[0]
  const step = inp.thresholds.length > 1 ? inp.thresholds[1] - inp.thresholds[0] : 1
  const minVal = pts.reduce((m, p) => Math.min(m, p.v), Infinity)
  const floor = Math.min(minT, minVal) - step
  const inv2s2 = 1 / (2 * sigma * sigma)
  for (let j = 0; j < ny; j++) {
    // d3-contour row 0 is the top of the image: north
    const y = y1 - (j + 0.5) * dy
    for (let i = 0; i < nx; i++) {
      const x = x0 + (i + 0.5) * dx
      const hx = Math.floor(x / cs), hy = Math.floor(y / cs)
      let ws = 0, vs = 0, near = Infinity
      for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) {
        const l = hash.get(`${hx + a},${hy + b}`)
        if (!l) continue
        for (const idx of l) {
          const p = pts[idx]
          const d2 = (p.x - x) ** 2 + (p.y - y) ** 2
          if (d2 > cut * cut) continue
          const wgt = Math.exp(-d2 * inv2s2)
          ws += wgt
          vs += wgt * p.v
          if (d2 < near) near = d2
        }
      }
      values[j * nx + i] = ws > 1e-3 && near < radius * radius ? vs / ws : floor
    }
  }
  const gen = contours().size([nx, ny]).thresholds(inp.thresholds).smooth(true)
  const bands = gen(Array.from(values))
  const features = bands
    .filter((b) => b.coordinates.length)
    .map((b) => ({
      type: 'Feature' as const,
      properties: { v: b.value, c: inp.color ? inp.color(b.value) : '' },
      geometry: {
        type: 'MultiPolygon' as const,
        coordinates: b.coordinates.map((poly) => poly.map((ring) => ring.map(([gx, gy]) => [ilon(x0 + gx * dx), ilat(y1 - gy * dy)]))),
      },
    }))
  return { type: 'FeatureCollection', features }
}

// One worker builds every surface; requests carry an id, and its replies come back in order. Where no worker can
// start, the bands are built here instead.
let worker: Worker | null | undefined
let nextId = 0
const waiting = new Map<number, (r: { fc: FeatureCollection; ms: number }) => void>()

/** The bands for `inp` (uncoloured: `properties.v` is each band's threshold), built in the contour worker, and the
 * build's time in ms. */
export function contourBands(inp: Omit<ContourInput, 'color'>): Promise<{ fc: FeatureCollection; ms: number }> {
  if (worker === undefined) {
    try {
      worker = new Worker(new URL('./contour.worker.ts', import.meta.url), { type: 'module' })
      worker.onmessage = (e: MessageEvent<{ id: number; fc: FeatureCollection; ms: number }>) => {
        waiting.get(e.data.id)?.(e.data)
        waiting.delete(e.data.id)
      }
    } catch {
      worker = null
    }
  }
  if (!worker) {
    const t0 = performance.now()
    const fc = buildContours(inp)
    return Promise.resolve({ fc, ms: performance.now() - t0 })
  }
  const id = ++nextId
  return new Promise((resolve) => {
    waiting.set(id, resolve)
    worker!.postMessage({ id, inp })
  })
}
