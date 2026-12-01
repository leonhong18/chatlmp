// The Time series tool on an inputs file: only the file's days can run, a failure written for the command line reads in
// words, the sample says how it reaches a case whose areas are not its zones, and the footer names no run id or command.
import assert from 'node:assert/strict'
import type { TsJob } from '../src/tools/timeseries-api'
import { openSmall, tsJob, tsResult } from './fixtures'
import { byText, fire, mockFetch, mount, scaleTimers, settle, text, type Reply } from './helpers'

// The panel on the small network (areas NORTH and SOUTH), its inputs and what a finished run reads back
async function setUp(inputs: unknown, done: TsJob = tsJob('done', tsResult(2, 0))) {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const ts = await import('../src/tools/timeseries')
  S.activeTool.value = 'timeseries'
  mockFetch((r): Reply => {
    if (r.path === '/api/timeseries/inputs') return { body: inputs }
    if (r.method === 'POST' && r.path.endsWith('/timeseries/jobs')) return { body: tsJob('running') }
    if (r.path.includes('/hours/')) return { body: { ts: '2026-06-01T02', lmp: [], congestion: [], p: [], loading: [], mu: [], off: [], pairs: [], pairs_total: 0 } }
    if (r.method === 'GET' && r.path.startsWith('/api/timeseries/jobs/')) return { body: done }
    return { body: {} }
  })
  const Panel = getTool('timeseries')!.Panel
  const root = mount(<Panel />)
  return { root, ts }
}

const day = (days: string[], load = ['NORTH', 'SOUTH', 'SYSTEM']) => ({ inputs: 'sample.csv', file: 'sample.csv', first: `${days[0]}T01`,
  last: `${days[days.length - 1]}T24`, days, hours: 24 * days.length, load, wind: [], solar: [], installed: {} })
const withSample = (sample: unknown) => ({ providers: [], sample, coupling: 'none' })
const daysSeg = (root: ReturnType<typeof mount>, d: string) => root.querySelector(`[aria-label="Days"] [data-id="${d}"]`)!
const run = (root: ReturnType<typeof mount>) => byText(root, '.empty-state button', /^Run/)!

function pickDate(root: ReturnType<typeof mount>, v: string) {
  const el = root.querySelector('input[type="date"]')!
  ;(el as unknown as { value: string }).value = v
  fire(el, 'change')
}

export async function test_a_one_day_file_offers_one_day() {
  const { root } = await setUp(withSample(day(['2026-10-10'])))
  await settle()
  assert.equal(daysSeg(root, '1').getAttribute('disabled'), null)
  for (const d of ['2', '3', '7']) assert.equal(daysSeg(root, d).getAttribute('disabled'), 'true', `${d} days are not in the file`)
  assert.equal(run(root).getAttribute('disabled'), null)
  assert.match(text(root.querySelector('.empty-state')), /run the Operating Day above/)
}

export async function test_a_day_outside_the_file_is_named_in_words() {
  const { root } = await setUp(withSample(day(['2026-10-10', '2026-10-11', '2026-10-12'])))
  await settle()
  fire(daysSeg(root, '3'), 'click')
  await settle()
  assert.match(text(run(root)), /Run 3 days/)
  assert.match(text(root.querySelector('.empty-state')), /run the 3 days from the Operating Day above/, 'the text matches the button')
  pickDate(root, '2026-10-11') // two days left: the count drops to the longest that fits
  await settle()
  assert.match(text(run(root)), /Run 2 days/)
  assert.equal(daysSeg(root, '3').getAttribute('disabled'), 'true')
  pickDate(root, '2026-10-20')
  await settle()
  assert.equal(run(root).getAttribute('disabled'), 'true')
  assert.match(text(root.querySelector('.empty-state')), /Pick a day the file covers \(2026-10-10 to 2026-10-12\)/)
  assert.doesNotMatch(text(root), /--start/)
}

export async function test_a_failure_for_the_command_line_reads_in_words() {
  const failed = tsJob('failed')
  failed.job.error = { code: 'not_found', message: 'the inputs file sample.csv has no hour 2026-10-12T01 (24 of 24 hours missing); it covers 2026-10-10T01..2026-10-10T24',
    fix: 'pick hours the file covers (--start 2026-10-10), or add them to the file' }
  const { root, ts } = await setUp(withSample(day(['2026-10-10'])), failed)
  await settle()
  await ts.runTimeseries()
  await settle()
  const banner = text(byText(root, '.banner', /The run failed/))
  assert.doesNotMatch(banner, /--start|T01/)
  assert.match(banner, /2026-10-10 HE 01 to 2026-10-10 HE 24/)
  assert.match(banner, /pick a day the file covers/)
}

export async function test_the_sample_on_another_case_says_it_is_scaled() {
  const { root } = await setUp(withSample(day(['2026-10-10'], ['COAST', 'WEST', 'SYSTEM'])))
  await settle()
  const src = text(root.querySelector('.ts-src'))
  assert.match(src, /the Texas2k system load shape, scaled to this case/)
  assert.doesNotMatch(src, /zones/)
  assert.doesNotMatch(root.querySelector('[data-id="sample"]')!.getAttribute('title') ?? '', /\.csv|\//, 'no repository path')
}

export async function test_the_sample_on_its_own_areas_loads_by_zone() {
  const { root } = await setUp(withSample(day(['2026-10-10'])))
  await settle()
  assert.match(text(root.querySelector('.ts-src')), /load by 2 zones/)
}

export async function test_the_footer_names_no_run_and_no_market() {
  const r = tsResult(2, 0)
  r.notes = { ...r.notes, profile: 'some-zone', load_basis: 'absolute', inputs: 'archive' }
  const { root, ts } = await setUp(withSample(day(['2026-10-10'])), tsJob('done', r))
  await settle()
  await ts.runTimeseries()
  await settle()
  const foot = text(root.querySelector('.ts-foot'))
  assert.doesNotMatch(foot, /ts-1|chatlmp|ERCOT/)
  assert.match(foot, /Load follows the inputs' own zones \(at the inputs' MW\)/)
}
