// Shared helpers for the unit tests (scripts/unit.mjs runs every `test*` export of `unit/*.test.ts(x)`, each in a fresh
// module graph and a fresh DOM from unit/dom.ts).
import { render, type ComponentChild } from 'preact'
import type { Network } from '../src/api'
import { FakeEvent, type FakeElement } from './dom'

export { scaleTimers } from './dom'

/** Render into a new element in the document's body. */
export function mount(vnode: ComponentChild): FakeElement {
  const doc = document as unknown as { createElement(t: string): FakeElement; body: FakeElement }
  const root = doc.createElement('div')
  doc.body.appendChild(root)
  render(vnode, root as unknown as Element)
  return root
}

/** Let pending renders, effects and replies land (a few turns of the event loop). */
export async function settle(turns = 8) {
  for (let i = 0; i < turns; i++) await new Promise((r) => setTimeout(r, 0))
}

/** Wait until `cond` holds (each check after a turn of the event loop); fails after `ms` of real time. */
export async function until(cond: () => unknown, what: string, ms = 3000) {
  const t0 = Date.now()
  while (!cond()) {
    if (Date.now() - t0 > ms) throw new Error(`timed out waiting for ${what}`)
    await new Promise((r) => setTimeout(r, 0))
  }
}

/** Text as a person reads it: whitespace collapsed. */
export const text = (el: { textContent: string | null } | null | undefined) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim()

/** The first element matching `sel` whose text matches `re`. */
export function byText(root: FakeElement, sel: string, re: RegExp): FakeElement | null {
  return root.querySelectorAll(sel).find((el) => re.test(text(el))) ?? null
}

export function fire(el: FakeElement | null | undefined, type: string, init: Record<string, unknown> = {}) {
  if (!el) throw new Error(`no element to fire ${type} on`)
  return el.dispatchEvent(new FakeEvent(type, init))
}

// ---- the API ------------------------------------------------------------------------------------------------------
export interface Request { method: string; path: string; body: any }
export type Reply = { status?: number; body?: unknown } | 'network-error'
export type Route = (r: Request) => Reply | Promise<Reply>

/** Answer every fetch with `route` (a thrown error or 'network-error' is a failed request); returns the requests seen. */
export function mockFetch(route: Route): Request[] {
  const seen: Request[] = []
  ;(globalThis as any).fetch = async (path: string, init: { method?: string; body?: string } = {}) => {
    const r: Request = { method: init.method ?? 'GET', path: String(path), body: init.body ? JSON.parse(init.body) : undefined }
    seen.push(r)
    const reply = await route(r)
    if (reply === 'network-error') throw new TypeError('Failed to fetch')
    const status = reply.status ?? 200
    return { ok: status < 400, status, statusText: status < 400 ? 'OK' : 'Error', json: async () => reply.body }
  }
  return seen
}

// ---- a small network --------------------------------------------------------------------------------------------
/** A four-bus, four-branch network in two areas, with keys, enough for the panels and actions to read. */
export function smallNetwork(session = 's1'): Network {
  return {
    session,
    case: { id: 'unit', name: 'Unit', buses: 4, branches: 4, lines: 4, transformers: 0, generators: 2, load_mw: 100, areas: 2, geo: true, base_mva: 100,
      bounds: [-100, 30, -99, 31], terms: '', has_renewables: false, cost_models: ['studio'], kind: 'grid' },
    buses: { id: [1, 2, 3, 4], name: ['A', 'B', 'C', 'D'], kv: [345, 345, 345, 345], area: [1, 1, 2, 2], zone: [1, 1, 2, 2], lon: [-100, -99.8, -99.4, -99.2],
      lat: [30, 30.2, 30.6, 30.8], sub: [0, 1, 2, 3], pd: [0, 50, 0, 50], qd: [0, 0, 0, 0], vmin: [0.95, 0.95, 0.95, 0.95], vmax: [1.05, 1.05, 1.05, 1.05],
      key: ['A', 'B', 'C', 'D'] },
    branches: { f: [0, 1, 2, 0], t: [1, 2, 3, 3], kind: ['l', 'l', 'l', 'l'], kv: [345, 345, 345, 345], rate: [100, 100, 100, 100], r: [0, 0, 0, 0],
      x: [0.1, 0.1, 0.1, 0.1], b: [0, 0, 0, 0], tap: [1, 1, 1, 1], ckt: ['1', '1', '1', '1'], key: ['L1', 'L2', 'L3', 'L4'] },
    gens: { bus: [0, 2], fuel: ['gas', 'gas'], pmax: [200, 200], pmin: [0, 0], nameplate: [200, 200], on0: [true, true], key: ['G1', 'G2'] },
    areas: { 1: 'NORTH', 2: 'SOUTH', 3: 'EAST' }, zones: { 1: 'Z1', 2: 'Z2' }, subs: {},
  }
}
