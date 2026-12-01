// The OPF tool says what its prices are: a penalty-priced or unmonitored SCOPF never sits under a plain "certified"
// badge, the security-constrained mode monitors 345 kV and up by default (a link's ?monitor_kv= overrides), prices
// below a cent read "< $0.01", and zero prices on a case's own costs or a case without ratings are explained.
// Static imports stay off the store: the link test sets the location before the store first reads it.
import assert from 'node:assert/strict'
import type { Network, OPFPayload, ScopfBlock } from '../src/api'
import { mockFetch, mount, settle, smallNetwork, text } from './helpers'

// The solver's notes as it words them for every client (backend engine/scopf.py `result_notes`).
const PENALTY_NOTE = '57 pairs on penalty slack: LMPs carry penalty prices. The dispatch leaves these (element, contingency) pairs over '
  + 'their limits (up to 412.3 MW), so λ and the LMPs include violation penalties (up to $1,050,000/MWh), not only offer prices. '
  + '`certified` still means only that nothing outside the LP is violated (docs/scopf.md), not that this dispatch is secure. '
  + 'To price from offers, monitor only higher voltages: monitor_min_kv 345 (CLI `--monitor-min-kv 345`).'
const EMPTY_NOTE = 'Nothing monitored: this equals a plain OPF. No in-service branch has a rating at or above 345 kV, so no network '
  + 'limit, in the base case or after a contingency, constrains this dispatch and `certified` holds trivially. Rate the branches '
  + '(`branch_rating` edits) or lower monitor_min_kv.'

function net(id: string, kv: number[], rate = 100): Network {
  const n = smallNetwork()
  return { ...n, case: { ...n.case, id, cost_models: ['studio', 'case'] }, buses: { ...n.buses, kv }, branches: { ...n.branches, rate: n.branches.rate.map(() => rate) } }
}

function payload(over: Partial<OPFPayload['summary']> = {}, scopf?: Partial<ScopfBlock>): OPFPayload {
  const summary = { cost_per_h: 1000, lambda: 25, lmp_min: 20, lmp_max: 30, lmp_load_weighted: 25, binding: 1, congestion_rent: 10, gen_mw: 100,
    load_mw: 100, solve_ms: 5, backend: 'highs', cost_model: 'studio', max_loading: 100, ...over }
  const sc: ScopfBlock | undefined = scopf && {
    status: 'Certified', certified: true, inputs_hash: 'e0aa48419fb38c63', objective: 1, cost_per_h: summary.cost_per_h, lambda: summary.lambda,
    lambda_slack: summary.lambda, reference: 'slack', lmp_load_weighted: summary.lmp_load_weighted, max_violation_mw: 0, binding_pairs: 1,
    unenforced_pairs: 0, pairs: [{ element: 'A – B #1', branch: 0, element_branches: [0], kv: 345, contingency: 'C – D #1', contingency_id: 2,
      outaged_branches: [2], tripped_units: [], islanding: false, shadow_price: 0.003, direction: 1, flow: 100, limit: 100, violation: 0,
      enforced: true, penalty: 5000, iteration: 1 }], pairs_total: 1,
    bus: { lmp: [20, 25, 30, 25], energy: [25, 25, 25, 25], congestion: [0, 0, 0, 0] }, reserves: null,
    counts: { monitored: 4, contingencies: 4, active: 4, single: 4, multi: 0, islanding: 0, skipped: {}, rows: 3, iterations: 2, pairs_checked: 16 },
    iterations: [], timings: { total_ms: 40 }, options: { contingencies: 'n1', reserves: 'off', reference: 'slack', penalty: null, monitor_min_kv: 0 },
    ...scopf,
  }
  return { mode: 'opf', ...(sc ? { kind: 'scopf' as const, scopf: sc } : {}), version: 0, status: 'optimal', objective: 1, lambda: summary.lambda,
    bus: { lmp: [summary.lmp_min, summary.lambda, summary.lmp_max, summary.lambda] }, branch: { p: [0, 0, 0, 0], loading: [0, 0, 0, 0], mu: [0, 0, 0, 0] },
    gen: { p: [60, 40] }, binding: [{ branch: 0, label: 'A – B #1', mu: 0.004, dir: 1, flow: 100, limit: 100, violation: 0, kv: 345 }], summary }
}

async function tool() {
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  return getTool('opf')!
}

/** Open `n` with `p` as the OPF result in `mode`, and render the panel. */
async function open(n: Network, p: OPFPayload | null, mode: 'base' | 'scopf') {
  mockFetch(() => ({ body: {} }))
  const S = await import('../src/store')
  const F = await import('./fixtures')
  S.network.value = n
  S.wstate.value = { ...F.state(), cost_model: p?.summary.cost_model ?? 'studio' }
  S.opfMode.value = mode
  S.opf.value = p
  const t = await tool()
  const root = mount(<t.Panel />)
  await settle()
  return { S, t, root }
}

const banners = (root: ReturnType<typeof mount>) => root.querySelectorAll('.banner')

export async function test_security_constrained_mode_monitors_345_kv_and_up_by_default() {
  const S = await import('../src/store')
  S.network.value = net('mixed', [138, 138, 345, 345])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 345, 'a case with 345 kV monitors from there')
  S.scopfOptions.value = { ...S.scopfOptions.value, monitor_min_kv: 0 } // the user picks All
  S.network.value = { ...net('mixed', [138, 138, 345, 345]), session: 's2' }
  assert.equal(S.scopfOptions.value.monitor_min_kv, 0, 'a pick holds while the same case is open')
  S.network.value = net('low', [115, 115, 230, 230])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 0, 'a case with nothing at 345 kV monitors every rated branch')
  S.network.value = net('high', [138, 345, 500, 500])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 345)
  S.network.value = net('ehv', [138, 138, 500, 500])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 500, 'the lowest offered class at or above 345 kV, so the control shows it')
}

export async function test_a_links_monitored_voltage_overrides_the_default() {
  ;(globalThis as any).location = new URL('http://127.0.0.1/?opf=scopf&monitor_kv=0')
  const S = await import('../src/store')
  S.network.value = net('mixed', [138, 138, 345, 345])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 0, "the link's All holds for the case it opens")
  S.network.value = net('other', [138, 138, 345, 345])
  assert.equal(S.scopfOptions.value.monitor_min_kv, 345, 'another case opens at its own default')
}

export async function test_a_penalty_priced_scopf_is_not_certified_and_says_why_in_plain_words() {
  const { t, root } = await open(net('mixed', [138, 138, 345, 345]), payload({ lambda: 23864.81 }, { unenforced_pairs: 57, notes: [PENALTY_NOTE] }), 'scopf')
  assert.deepEqual(t.status!(), { label: 'SCOPF · 57 limits relaxed at penalty', tone: 'warn' }, 'the chip counts them')
  assert.equal(banners(root).length, 1, 'one banner, no second unenforced-pairs one')
  const b = text(banners(root)[0])
  assert.match(b, /57 pairs on penalty slack/)
  assert.match(b, /monitor only higher voltages: Monitored ≥ 345 kV\.$/)
  assert.match(b, /“Certified” still means/)
  for (const raw of ['`', 'monitor_min_kv', 'docs/', 'CLI', '--']) assert.ok(!b.includes(raw), `no ${raw} on screen: ${b}`)
  assert.doesNotMatch(text(root.querySelector('.scopf-foot')), /run|e0aa48/, 'the footer names no run hash')
}

export async function test_one_relaxed_scopf_limit_is_counted_in_the_singular() {
  const { scopfPenaltyLabel } = await import('../src/tools/opf')
  assert.equal(scopfPenaltyLabel(1), 'SCOPF · 1 limit relaxed at penalty')
  assert.equal(scopfPenaltyLabel(1234), 'SCOPF · 1,234 limits relaxed at penalty')
}

export async function test_nothing_monitored_is_said_and_never_certified() {
  const { t, root } = await open(net('mixed', [138, 138, 345, 345], 0),
    payload({}, { pairs: [], binding_pairs: 0, notes: [EMPTY_NOTE], counts: { monitored: 0, contingencies: 4, active: 4, single: 4, multi: 0, islanding: 0,
      skipped: {}, rows: 0, iterations: 1, pairs_checked: 0 } }), 'scopf')
  assert.deepEqual(t.status!(), { label: 'SCOPF · nothing monitored', tone: 'warn' })
  const b = text(banners(root)[0])
  assert.match(b, /“certified” holds trivially\. Rate the branches or lower the Monitored voltage\.$/)
  assert.ok(!b.includes('branch_rating') && !b.includes('`'), b)
}

export async function test_an_older_server_without_notes_still_warns() {
  const { t, root } = await open(net('mixed', [138, 138, 345, 345]), payload({}, { unenforced_pairs: 3 }), 'scopf')
  assert.equal(t.status!()?.label, 'SCOPF · 3 limits relaxed at penalty')
  assert.equal(banners(root).length, 1)
  assert.match(text(banners(root)[0]), /^3 pairs on penalty slack: .* penalty prices \(by kV\).* set Monitored to ≥ 345 kV\.$/)
}

export async function test_a_clean_scopf_is_certified_with_no_banner() {
  const { t, root } = await open(net('mixed', [138, 138, 345, 345]), payload({}, { notes: [] }), 'scopf')
  assert.deepEqual(t.status!(), { label: 'SCOPF certified', tone: 'ok' })
  assert.equal(banners(root).length, 0)
  assert.match(text(root.querySelector('.ctg-list')), /< \$0\.01/, 'a shadow price under a cent is not "$0.00"')
}

export async function test_the_controls_name_no_market() {
  const { root } = await open(net('mixed', [138, 138, 345, 345]), null, 'scopf')
  const words = [text(root), ...root.querySelectorAll('[title]').map((e) => e.getAttribute('title') ?? '')].join(' ')
  assert.match(words, /A penalty set by voltage class/, 'the hover titles are read too')
  for (const w of ['ERCOT', 'Att. P', 'AS Plan', 'NP 4', 'SCED', 'DAM']) assert.ok(!words.includes(w), `no "${w}" in the OPF controls`)
  assert.ok(root.querySelector('[aria-label="Violation price"] [data-id="attp"]'), 'the penalty choice is still there')
  assert.equal(text(root.querySelector('[aria-label="Violation price"] [data-id="attp"]')), 'Penalty by kV')
  assert.equal(root.querySelector('[aria-label="Monitored voltage"] [aria-checked="true"]')?.getAttribute('data-id'), '345')
}

export async function test_zero_prices_on_the_cases_own_costs_are_explained() {
  const p = payload({ cost_model: 'case', lambda: 0, lmp_min: 0, lmp_max: 0, lmp_load_weighted: 0 })
  const { root } = await open(net('mixed', [138, 138, 345, 345]), p, 'base')
  assert.match(text(root.querySelector('.zero-prices')), /^Every price is about \$0 with this case's own costs: .* Use Fuel-based costs for meaningful prices\.$/)
  assert.match(text(root.querySelector('.list')), /< \$0\.01/, 'a shadow price under a cent is not "$0.00"')
}

export async function test_real_prices_and_studio_costs_get_no_zero_price_hint() {
  const { root } = await open(net('mixed', [138, 138, 345, 345]), payload({ cost_model: 'case' }), 'base')
  assert.equal(root.querySelector('.zero-prices'), null)
}

export async function test_a_base_opf_that_relaxed_limits_says_how_many_and_is_not_ok() {
  // the solver's words (backend engine/opf.py `status_label`): limits are soft, so HiGHS calls it optimal either way
  const p = { ...payload({ relaxed_limits: 154, relaxed_mw: 40559.2 }), status: 'Optimal (154 limits relaxed at penalty)', solver_status: 'Optimal' }
  const { t, root } = await open(net('mixed', [138, 138, 345, 345]), p, 'base')
  assert.deepEqual(t.status!(), { label: 'Optimal (154 limits relaxed at penalty)', tone: 'warn' })
  assert.match(text(root), /Optimal \(154 limits relaxed at penalty\) ·/, 'the panel shows the status as the solver words it')
  assert.match(text(root.querySelector('.opf-relaxed')),
    /^154 branch limits relaxed at the penalty \(40,559\.2 MW over in total\): .* penalty prices, not only offer prices\.$/)
}

export async function test_a_base_opf_within_every_limit_is_ok_with_no_banner() {
  const p = { ...payload({ relaxed_limits: 0, relaxed_mw: 0 }), status: 'Optimal', solver_status: 'Optimal' }
  const { t, root } = await open(net('mixed', [138, 138, 345, 345]), p, 'base')
  assert.deepEqual(t.status!(), { label: 'Optimal', tone: 'ok' })
  assert.equal(root.querySelector('.opf-relaxed'), null)
}

export async function test_a_case_without_ratings_says_so() {
  const p = { ...payload(), binding: [] }
  const { root } = await open(net('unrated', [138, 138, 345, 345], 0), p, 'base')
  assert.match(text(root), /This case has no branch ratings, so no limit can bind: one price everywhere\./)
}
