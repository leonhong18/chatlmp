// The Build tool's Connect form and its panel: between two stations the default is a line at a voltage both have (a click
// names a station by its top bus, which is no choice of voltage); a transformer only within one station or when no
// voltage matches. The bus picks read as names, not bus numbers, and the panel shows no command text after a change.
import assert from 'node:assert/strict'
import type { Network } from '../src/api'
import * as S from '../src/store'
import { build } from './build-setup'
import { mount, settle, smallNetwork, text } from './helpers'

/** Two stations, Alpha and Beta, one bus per listed kV (named "<station> <kV>", numbered from 1), and typical tables. */
function twoStations(alpha: number[], beta: number[], names?: string[]): Network {
  const net = smallNetwork()
  const kv = [...alpha, ...beta]
  const at = kv.map((_, i) => (i < alpha.length ? 0 : 1))
  const name = names ?? kv.map((k, i) => `${at[i] ? 'Beta' : 'Alpha'} ${k}`)
  const z = kv.map(() => 0)
  net.buses = { id: kv.map((_, i) => i + 1), name, kv, area: kv.map(() => 1), zone: kv.map(() => 1), lon: at.map((s) => -100 + s), lat: at.map(() => 30),
    sub: at, pd: z, qd: z, vmin: kv.map(() => 0.95), vmax: kv.map(() => 1.05), key: name.map((n, i) => `${n} #${i}`) }
  net.branches = { f: [0], t: [alpha.length], kind: ['l'], kv: [kv[0]], rate: [100], r: [0], x: [0.1], b: [0], tap: [1], ckt: ['1'], key: ['L1'] }
  net.gens = { bus: [0], fuel: ['gas'], pmax: [200], pmin: [0], nameplate: [200], on0: [true], key: ['G1'] }
  net.subs = { 0: 'Alpha', 1: 'Beta' }
  const line = (k: number) => ({ kv: k, r: 0.05, x: 0.4, b: 3, rate: k * 3, label: `${k} kV conductor`, source: 'test table' })
  net.typical = { source: 'test table', lines: [line(345), line(138), line(115)],
    transformers: [{ hv: 345, lv: 138, mva: 400, x: 0.12, xr: 30, label: 'bank', source: 'test table' },
      { hv: 345, lv: 115, mva: 600, x: 0.12, xr: 30, label: 'bank', source: 'test table' }],
    fuel: { cost: { other: 20 }, gas: { floor: 30, premium: 10, scale_mw: 100 }, jitter: 0, source: 'test table' } }
  return net
}

/** Open Connect from station `a` to station `b` as two map clicks would; the form's From, To and branch kind. */
async function connect(net: Network, a: number, b: number) {
  S.network.value = net
  S.history.value = { undo: [], redo: [], version: 0 }
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const B = await import('../src/tools/build-api')
  B.mode.value = 'connect'
  B.ends.value = { a: B.subKey(a), b: B.subKey(b) }
  const Panel = getTool('build')!.Panel
  const root = mount(<Panel />)
  await settle()
  const from = root.querySelector('select[name=from]'), to = root.querySelector('select[name=to]')
  assert.ok(from && to, 'the form shows both ends')
  // the minimal DOM keeps the value Preact sets as an attribute
  return { from: from.getAttribute('value'), to: to.getAttribute('value'), kind: root.querySelector('.bf-kind')?.getAttribute('data-kind'),
    options: [...from.querySelectorAll('option'), ...to.querySelectorAll('option')].map((o) => text(o)) }
}

export async function test_two_stations_default_to_a_line_at_the_voltage_they_share() {
  // the far station's top bus is 345 kV; the clicked end has only 115 kV
  const r = await connect(twoStations([115], [345, 115]), 0, 1)
  assert.equal(r.from, 'Alpha 115 #0')
  assert.equal(r.to, 'Beta 115 #2', 'the far station’s 115 kV bus, not its top bus')
  assert.equal(r.kind, 'line')
}

export async function test_the_from_end_moves_to_a_shared_voltage() {
  // the first station's top bus (345 kV) has no match across: its 138 kV bus does
  const r = await connect(twoStations([345, 138], [138, 115]), 0, 1)
  assert.equal(r.from, 'Alpha 138 #1')
  assert.equal(r.to, 'Beta 138 #2')
  assert.equal(r.kind, 'line')
}

export async function test_no_shared_voltage_defaults_to_a_transformer() {
  const r = await connect(twoStations([345], [115]), 0, 1)
  assert.equal(r.to, 'Beta 115 #1')
  assert.equal(r.kind, 'transformer')
}

export async function test_one_station_defaults_to_a_transformer() {
  const r = await connect(twoStations([345, 138], [115]), 0, 0)
  assert.equal(r.from, 'Alpha 345 #0')
  assert.equal(r.to, 'Alpha 138 #1')
  assert.equal(r.kind, 'transformer')
}

export async function test_bus_picks_name_buses_without_their_numbers() {
  const r = await connect(twoStations([115], [345, 115]), 0, 1)
  assert.deepEqual(r.options, ['115 kV · Alpha 115', '345 kV · Beta 345', '115 kV · Beta 115'])
}

export async function test_two_buses_that_read_alike_keep_their_numbers() {
  const r = await connect(twoStations([115], [115, 115], ['Alpha', 'Beta', 'Beta']), 0, 1)
  assert.deepEqual(r.options.slice(1), ['115 kV · Beta (bus 2)', '115 kV · Beta (bus 3)'])
}

export async function test_the_panel_shows_no_command_after_a_change() {
  await build({ before: [40, 30, 20, 10], after: [41, 31, 21, 11], opfAfter: { body: { summary: { lmp_load_weighted: 40 } } } })
  const body = text(document.body as unknown as { textContent: string | null })
  assert.doesNotMatch(body, /as the CLI writes it|--edit|pd=10/)
}
