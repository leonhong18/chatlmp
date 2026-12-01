// The Time series tool's hour card. While an hour's details are on their way, or after they failed to load, the
// card says so; "No limit binds this hour" is only for an hour whose details came back without a binding pair.
import assert from 'node:assert/strict'
import { openSmall, tsJob, tsResult } from './fixtures'
import { byText, fire, mockFetch, mount, scaleTimers, settle, text, until, type Reply } from './helpers'

export async function setUp(hourReply: () => Reply | Promise<Reply>, inputs: unknown = { providers: [], sample: null, coupling: 'none' }) {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const ts = await import('../src/tools/timeseries')
  S.activeTool.value = 'timeseries'
  const hours: string[] = []
  mockFetch((r): Reply | Promise<Reply> => {
    if (r.path === '/api/timeseries/inputs') return { body: inputs }
    if (r.method === 'POST' && r.path.endsWith('/timeseries/jobs')) return { body: tsJob('running') }
    if (r.path.includes('/hours/')) { hours.push(r.path); return hourReply() }
    if (r.method === 'GET' && r.path.startsWith('/api/timeseries/jobs/')) return { body: tsJob('done', tsResult(2, 3)) }
    return { body: {} }
  })
  const Panel = getTool('timeseries')!.Panel
  const root = mount(<Panel />)
  return { root, hours, ts, getTool }
}

const hourCard = (root: ReturnType<typeof mount>) => text(byText(root, '.sec', /^Hour ·/) ?? root)

export async function test_an_hour_on_its_way_is_not_called_unbound() {
  let release: (r: Reply) => void = () => {}
  const { root, hours, ts } = await setUp(() => new Promise<Reply>((ok) => { release = ok }))
  void ts.runTimeseries()
  await until(() => hours.length, 'the hour request')
  await settle()
  const card = hourCard(root)
  assert.match(card, /Binding pairs3/, 'the hour row counts 3 binding pairs')
  assert.doesNotMatch(card, /No limit binds/, 'its details are still loading')
  assert.match(card, /Reading the hour/)
  release({ body: { ts: '2026-06-01T02', lmp: [], congestion: [], p: [], loading: [], mu: [], off: [], pairs: [], pairs_total: 0 } })
  await settle()
  assert.match(hourCard(root), /No limit binds/, 'loaded with no pair: one price everywhere')
}

export async function test_an_hour_that_failed_to_load_says_so() {
  let fail = true
  const { root, hours, ts } = await setUp(() => (fail ? { status: 500, body: { detail: 'hour store unreadable' } }
    : { body: { ts: '2026-06-01T02', lmp: [], congestion: [], p: [], loading: [], mu: [], off: [], pairs: [], pairs_total: 0 } }))
  await ts.runTimeseries()
  await until(() => hours.length, 'the hour request')
  await settle()
  const card = hourCard(root)
  assert.doesNotMatch(card, /No limit binds/, 'a failed load is not an unbound hour')
  assert.match(card, /hour store unreadable/)
  fail = false
  fire(byText(root, 'button', /^Try again$/), 'click')
  await settle()
  assert.match(hourCard(root), /No limit binds/)
}
