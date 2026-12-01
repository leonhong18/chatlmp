// The contour worker: builds the bands of one surface off the main thread (contour.ts, `contourBands`).
import { buildContours, type ContourInput } from './contour'

self.onmessage = (e: MessageEvent<{ id: number; inp: Omit<ContourInput, 'color'> }>) => {
  const t0 = performance.now()
  const fc = buildContours(e.data.inp)
  ;(self as unknown as Worker).postMessage({ id: e.data.id, fc, ms: performance.now() - t0 })
}
