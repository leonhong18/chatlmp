// The analysis panels on cases they were not first written for: a case with no branch ratings (Hosting, Contingency),
// many voltage classes (Hosting's pickers), no Texas areas (Transfer's hint), and lab rows measured on cases this
// build does not have (Lab).
import assert from 'node:assert/strict'
import type { Approx, CaseInfo, CtgItem } from '../src/api'
import type { HostingPayload, HostingSide } from '../src/tools/transfer-api'
import { ctg, ctgItem, openSmall } from './fixtures'
import { mockFetch, mount, settle, text } from './helpers'

async function panel(id: string) {
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const Panel = getTool(id)!.Panel
  return mount(<Panel />)
}

async function unratedNetwork(kv?: number[]) {
  openSmall()
  const S = await import('../src/store')
  const net = S.network.value!
  S.network.value = { ...net, branches: { ...net.branches, rate: [0, 0, 0, 0] }, buses: kv ? { ...net.buses, kv } : net.buses }
  return S
}

const side = (mw: number, top: HostingSide['top'] = []): HostingSide => ({ mw: [mw, mw], capped: [true, true], element: [-1, -1], contingency: [-2, -2],
  tdf: [0, 0], median: mw, capped_count: 2, top, ac: [] })

function hostingPayload(monitored: number, contingencies: 'n1' | 'none' = 'n1', monitor_min_kv = 0): HostingPayload {
  return { state: 'done', balance: 'gen', max_mw: 3000, buses: [0, 2],
    counts: { candidates: 2, monitored, contingencies: contingencies === 'n1' ? 4 : 0, skipped: {}, near_pairs: 0, refined: 0, pre_existing: 0 },
    timings: { total_ms: 3 }, gen: side(3000), load: side(3000), elements: {}, contingencies: {},
    options: { contingencies, monitor_min_kv } }
}

export async function test_hosting_on_an_unrated_case_says_nothing_limits_it() {
  await unratedNetwork()
  const H = await import('../src/tools/transfer-api')
  H.hosting.value = { payload: hostingPayload(0), version: 0 }
  const root = await panel('hosting')
  await settle()
  const t = text(root)
  assert.match(t, /This case has no branch ratings: nothing limits hosting, so every site shows the 3,000 MW study cap/)
  assert.doesNotMatch(t, /Best site/, 'no stats that say nothing')
  assert.doesNotMatch(t, /Best sites for generation/, 'and no empty list')
}

export async function test_hosting_with_ratings_but_none_monitored_names_the_voltage() {
  openSmall()
  const H = await import('../src/tools/transfer-api')
  H.hosting.value = { payload: hostingPayload(0, 'n1', 500), version: 0 }
  const root = await panel('hosting')
  await settle()
  assert.match(text(root), /No rated branch at 500 kV or above is in service: nothing limits hosting/)
  assert.doesNotMatch(text(root), /no branch ratings/)
}

export async function test_hosting_best_site_is_a_dash_when_no_site_is_limited() {
  openSmall()
  const H = await import('../src/tools/transfer-api')
  H.hosting.value = { payload: hostingPayload(4), version: 0 }
  const root = await panel('hosting')
  await settle()
  const best = root.querySelectorAll('.stat').find((s) => /Best site/.test(text(s)))
  assert.equal(text(best).replace(/^Best site/, ''), '—', 'not "1 MW"')
}

export async function test_hosting_map_carries_the_contingency_mode() {
  openSmall()
  const S = await import('../src/store')
  const H = await import('../src/tools/transfer-api')
  H.hosting.value = { payload: hostingPayload(4, 'none'), version: 0 }
  await settle()
  assert.equal((S.hostingMap.value as { n1?: boolean } | null)?.n1, false, 'a base-case run is not N-1')
  H.hosting.value = { payload: hostingPayload(4, 'n1'), version: 0 }
  await settle()
  assert.equal((S.hostingMap.value as { n1?: boolean } | null)?.n1, true)
}

export async function test_hosting_voltage_picks_become_menus_with_many_classes() {
  openSmall()
  const S = await import('../src/store')
  const net = S.network.value!
  S.network.value = { ...net, buses: { ...net.buses, id: [1, 2, 3, 4, 5, 6], kv: [66, 86, 115, 138, 230, 345] } } // IEEE 300's classes
  const root = await panel('hosting')
  await settle()
  assert.ok(root.querySelector('select[aria-label="Candidate voltage"]'), 'six classes: a menu')
  assert.ok(root.querySelector('select[aria-label="Monitored voltage"]'))
  assert.ok(!root.querySelector('[role=radiogroup][aria-label="Candidate voltage"]'))
}

export async function test_hosting_voltage_picks_stay_buttons_with_few_classes() {
  openSmall()
  const S = await import('../src/store')
  const net = S.network.value!
  S.network.value = { ...net, buses: { ...net.buses, kv: [138, 138, 345, 345] } }
  const root = await panel('hosting')
  await settle()
  assert.ok(root.querySelector('[role=radiogroup][aria-label="Candidate voltage"]'))
  assert.ok(!root.querySelector('select[aria-label="Candidate voltage"]'))
}

export async function test_contingency_on_an_unrated_case_shows_no_loading() {
  const S = await unratedNetwork()
  mockFetch((r) => (r.path.endsWith('/contingency/estimate')
    ? { body: { outages: 4, workers: 1, ms_per_outage: 0.1, full_s: 0, ac: true } } : { body: {} }))
  const item: CtgItem = ctgItem({ dc: { max_loading: 0, worst: 0, worst_label: '', overloads: [] } })
  S.ctg.value = ctg('done', [item], 4)
  const root = await panel('contingency')
  await settle()
  assert.equal(text(root.querySelector('.ctg-load')), '—', 'not 0.0%')
  assert.match(text(root), /This case has no branch ratings, so loading is not defined/)
  assert.match(text(root), /under 0\.1 s on 1 worker/, 'not "about 0.0 s"')
  assert.doesNotMatch(text(root), /0\.0 s/)
}

export async function test_contingency_on_a_rated_case_shows_loading() {
  openSmall()
  const S = await import('../src/store')
  mockFetch(() => ({ body: {} }))
  S.ctg.value = ctg('done', [ctgItem()], 4)
  const root = await panel('contingency')
  await settle()
  assert.equal(text(root.querySelector('.ctg-load')), '104.0%')
  assert.doesNotMatch(text(root), /no branch ratings/)
}

export async function test_transfer_names_the_classic_pair_only_where_it_exists() {
  openSmall() // areas NORTH, SOUTH, EAST
  const S = await import('../src/store')
  mockFetch(() => ({ body: {} }))
  const root = await panel('transfer')
  await settle()
  assert.doesNotMatch(text(root), /West → Coast/)
  S.network.value = { ...S.network.value!, areas: { 1: 'Coast', 2: 'West', 3: 'Far West' } }
  await settle()
  assert.match(text(root), /West → Coast is the classic/)
}

const row = (over: Partial<Approx>): Approx => ({ id: 'engine_dc', title: 'Kernel DC power flow', exact: 'the exact method', active: true, adopted: true,
  error: 0, error_metric: 'max |ΔP| MW', speedup: 60, summary: null, toggle: false, case: 'texas2k', ...over })

const cases = (ids: [string, string][]): CaseInfo[] => ids.map(([id, title]) => ({ id, title, description: '', available: true, reason: '' }))

export async function test_lab_rows_name_only_the_cases_at_hand() {
  const S = await import('../src/store')
  S.cases.value = cases([['texas2k', 'Texas2k · ACTIVSg2000'], ['ieee118', 'IEEE 118-bus'], ['ieee300', 'IEEE 300-bus']])
  S.approximations.value = [
    row({ verdict: 'exact on every case (texas2k, ieee118, ieee300, bigcase), and at least 62× faster' }),
    row({ id: 'n1_large', title: 'Pre-ordered Jacobian LU', case: 'bigcase', summary: '42 → 24 ms (median, 2 iterations)' }),
  ]
  const root = await panel('lab')
  await settle()
  const t = text(root)
  assert.match(t, /on every case \(Texas2k, IEEE 118-bus, IEEE 300-bus, one case not in this build\)/)
  assert.doesNotMatch(t, /bigcase/)
  assert.match(t, /\(median, 2 iterations\)/, 'other parentheses are left alone')
  assert.equal(root.querySelectorAll('.approx').filter((li) => /Measured on a case not in this build/.test(text(li))).length, 1,
    'only the row measured elsewhere says so')
  assert.doesNotMatch(t, /docs\/approximations/, 'no repository path')
  assert.match(t, /Full results are in the documentation/)
}
