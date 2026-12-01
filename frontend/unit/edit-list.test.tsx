// The edit list and the inspectors' editors read as a person would say them: no op names, keys, commands or tool calls
// on screen (Copy as CLI and Copy as MCP go to the clipboard, asked for at the click), a typed share of a value the case
// does not have is refused with the reason, an unrated branch and a "no limit" placeholder read as words, loads are
// named by their bus, and a unit with no fuel shows no fuel chip.
import assert from 'node:assert/strict'
import type { ElementsPayload, HistoryEntry, NowBase } from '../src/api'
import { openSmall } from './fixtures'
import { byText, fire, mockFetch, mount, settle, text, until, type Request } from './helpers'

const nb = (now: number | null, base: number | null = now): NowBase => ({ now, base })

function branchInfo(rate: NowBase, rate_b: NowBase, rate_c: NowBase): ElementsPayload {
  return { network_version: 0, gen: [], bus: [], branch: [{ row: 0, key: 'L1', label: 'A – B', transformer: false, values: {
    on: { now: true, base: true }, rate, rate_b, rate_c, r: nb(0), x: nb(0.1), b: nb(0), tap: nb(1), shift: nb(0) } }] }
}

async function section(kind: 'branch' | 'sub', id: number) {
  await import('../src/ui/inspector-edits')
  const { inspectorSections } = await import('../src/ui/inspector-registry')
  const parts = inspectorSections(kind, true)
  return mount(<>{parts.map((p) => <p.Component kind={kind} id={id} />)}</>)
}

/** Type `value` and press Enter, a render apart as in a browser. */
async function type(input: ReturnType<typeof mount> | null, value: string) {
  assert.ok(input, 'the field is there')
  ;(input as unknown as { value: string }).value = value
  fire(input, 'input')
  await settle()
  fire(input, 'keydown', { key: 'Enter' })
  await settle()
}

const shown = (el: ReturnType<typeof mount> | null) => (el as unknown as { value?: string })?.value ?? el?.getAttribute('value') ?? ''

export async function test_parse_value_refuses_a_share_of_nothing() {
  const { parseValue } = await import('../src/ui/inspector-edits')
  assert.equal(parseValue('80%', 200), 160)
  assert.equal(parseValue('1,200', 0), 1200, 'a plain number needs no base')
  assert.equal(parseValue('80%', 0, true), null, 'an unrated branch has no rating to take a share of')
  assert.equal(parseValue('80%', -5, true), null, 'nor a rating below 0')
  assert.equal(parseValue('80%', null), null)
  assert.equal(parseValue('80%', 0), null, 'a share of 0 is never what was meant')
  assert.equal(parseValue('80%', -5), -4, 'a value that may be negative takes a share of its own sign (x, phase shift, Pmin, cost)')
  assert.equal(parseValue('50%', NaN), null)
}

export async function test_a_share_of_a_negative_value_applies_and_of_zero_says_why() {
  openSmall()
  const info = branchInfo(nb(100), nb(0), nb(0))
  info.branch[0].values.x = nb(-0.02) // a series capacitor
  const seen = mockFetch((r) => (r.path.includes('/elements') ? { body: info } : { body: {} }))
  const root = await section('branch', 0)
  await until(() => root.querySelector('input[data-ed=x]'), 'the reactance field')
  await type(root.querySelector('input[data-ed=x]'), '50%')
  assert.equal(root.querySelector('.ed-why'), null, 'a negative x takes a share')
  const sent = seen.filter((r: Request) => r.method !== 'GET')
  assert.equal(sent.length, 1, 'and it is sent')
  assert.match(JSON.stringify(sent[0].body), /"x":-0\.01\b/)
  await type(root.querySelector('input[data-ed=r]'), '50%')
  assert.match(text(root.querySelector('.ed-why')), /case's r is 0, so a share of it is 0/)
  assert.equal(seen.filter((r: Request) => r.method !== 'GET').length, 1, 'nothing more is sent')
}

export async function test_a_share_of_an_unrated_branch_is_refused_with_the_reason() {
  openSmall()
  const seen = mockFetch((r) => (r.path.includes('/elements') ? { body: branchInfo(nb(0), nb(0), nb(0)) } : { body: {} }))
  const root = await section('branch', 0)
  await until(() => root.querySelector('input[data-ed=rate]'), 'the rating field')
  const rate = root.querySelector('input[data-ed=rate]')
  assert.equal(shown(rate), '', 'an unrated branch shows no 0.0')
  assert.equal(rate!.getAttribute('placeholder'), 'unrated')
  assert.equal(root.querySelector('[data-pick=rate-80]'), null, 'and offers no derate picks')
  await type(rate, '80%')
  assert.equal(seen.filter((r: Request) => r.method !== 'GET').length, 0, 'nothing is sent')
  assert.match(text(root.querySelector('.ed-why')), /no rating to take a share of/)
  await type(rate, '150')
  assert.equal(root.querySelector('.ed-why'), null, 'typing again clears the reason')
}

export async function test_rate_b_and_c_placeholders_are_not_shown() {
  openSmall()
  mockFetch((r) => (r.path.includes('/elements') ? { body: branchInfo(nb(100), nb(9999), nb(9999)) } : { body: {} }))
  const root = await section('branch', 0)
  await until(() => root.querySelector('input[data-ed=rate]'), 'the rating field')
  assert.equal(root.querySelector('input[data-ed=rate_b]'), null, 'a 9,999 Rate B and C are no limits: no fields for them')
  assert.doesNotMatch(text(root), /9,?999/)
}

export async function test_a_real_rate_b_shows_its_placeholder_rate_c_as_none() {
  openSmall()
  mockFetch((r) => (r.path.includes('/elements') ? { body: branchInfo(nb(100), nb(120), nb(9999)) } : { body: {} }))
  const root = await section('branch', 0)
  await until(() => root.querySelector('input[data-ed=rate_b]'), 'the Rate B field')
  assert.equal(shown(root.querySelector('input[data-ed=rate_b]')), '120.0')
  assert.equal(shown(root.querySelector('input[data-ed=rate_c]')), '')
  assert.equal(root.querySelector('input[data-ed=rate_c]')!.getAttribute('placeholder'), 'none')
}

export async function test_loads_are_named_by_their_bus_and_no_unknown_fuel_chip() {
  openSmall()
  const S = await import('../src/store')
  S.network.value = { ...S.network.value!, gens: { ...S.network.value!.gens, fuel: ['unknown', 'gas'] } }
  const info: ElementsPayload = { network_version: 0, branch: [],
    gen: [{ row: 0, key: 'G1', label: 'A', fuel: 'unknown', cost_editable: true, cost_model: 'studio',
      values: { on: { now: true, base: true }, p: nb(60), v: nb(1), pmax: nb(200), pmin: nb(0), cost: nb(20) } }],
    bus: [{ row: 0, key: 'A', label: 'Alpha V1', number: 1, values: { pd: nb(50), factor: nb(1) },
      loads: [{ key: 'L17', on: true, values: { pd: nb(50), qd: nb(10) } }] }] }
  mockFetch((r) => (r.path.includes('/elements') ? { body: info } : { body: {} }))
  const root = await section('sub', 0)
  await until(() => root.querySelector('.ed-load'), 'the load editor')
  const label = text(root.querySelector('.ed-load .ed-l'))
  assert.equal(label, 'Alpha V1')
  assert.doesNotMatch(text(root), /L17/, 'the load key stays off screen')
  assert.equal(root.querySelector('.ed-unit .fuel'), null, 'an unknown fuel has no chip')
}

const entry = (label: string, op: Record<string, unknown>, target?: HistoryEntry['target']): HistoryEntry => ({ label, op, target })

export async function test_kind_words_name_no_ops() {
  const { kindWord } = await import('../src/ui/edit-list')
  const br = { kind: 'branch' as const, key: '16-17-1', row: 21 }
  assert.equal(kindWord(entry('rating 0 → 200 MVA', { op: 'set', branch: 21, rate: 200 }, br)), 'rating')
  assert.equal(kindWord(entry('Open A – B', { op: 'branch_status', branch: 21, on: false }, br)), 'outage')
  assert.equal(kindWord(entry('Close A – B', { op: 'branch_status', branch: 21, on: true }, br)), 'back in service')
  assert.equal(kindWord(entry('Gen A → 50 MW', { op: 'gen_p', gen: 0, mw: 50 })), 'dispatch')
  assert.equal(kindWord(entry('cap', { op: 'set', gen: 0, pmax: 100 })), 'capacity')
  assert.equal(kindWord(entry('load', { op: 'set', load: 'L17', pd: 10, qd: 2 }, { kind: 'load', key: 'L17', row: 0 })), 'load')
  assert.equal(kindWord(entry('Trip gen at A', { op: 'gen_status', gen: 0, on: false })), 'trip')
  assert.equal(kindWord(entry('Add unit', { op: 'add_gen', bus: 1 })), 'new unit')
  assert.equal(kindWord(entry('Add T', { op: 'add_branch', kind: 'transformer' })), 'new transformer')
  assert.equal(kindWord(entry('Remove', { op: 'remove', branch: 3 })), 'removed')
  const ld = { kind: 'load' as const, key: 'L17', row: 0 }
  assert.equal(kindWord(entry('L17 off', { op: 'set', load: 'L17', active: false }, ld)), 'outage', 'a load taken out is an outage')
  assert.equal(kindWord(entry('L17 on', { op: 'set', load: 'L17', on: true }, ld)), 'back in service')
}

export async function test_the_edit_list_shows_no_commands_and_copies_at_the_click() {
  openSmall()
  const S = await import('../src/store')
  const br = { kind: 'branch' as const, key: '16-17-1', row: 0 }
  S.history.value = { undo: [entry('A – B: rating 100 → 200 MVA', { op: 'set', branch: 0, rate: 200 }, br),
    entry('Open A – B', { op: 'branch_status', branch: 0, on: false }, br)], redo: [], version: 2 }
  const copied: string[] = []
  // Node's own navigator has no clipboard: a fake one for this test, and the real one back after it (one process runs
  // every test, so a change to a global outlives the test that made it)
  const real = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  Object.defineProperty(globalThis, 'navigator', { configurable: true, writable: true,
    value: { userAgent: 'unit', clipboard: { writeText: async (t: string) => { copied.push(t) } } } })
  try { await copies(S, copied) } finally {
    if (real) Object.defineProperty(globalThis, 'navigator', real)
    else delete (globalThis as { navigator?: unknown }).navigator
  }
}

async function copies(S: typeof import('../src/store'), copied: string[]) {
  let n = 0
  const seen = mockFetch((r) => (r.path.endsWith('/reproduce')
    ? { body: { command: 'dc', case: 'unit', edits: [], cli: `chatlmp dc --case unit #${++n}`, mcp: { name: 'dc', arguments: { n } }, notes: [] } }
    : { body: {} }))
  const { EditItems, EditActions } = await import('../src/ui/edit-list')
  const root = mount(<><EditItems empty={null} /><EditActions /></>)
  await settle()
  const t = text(root)
  assert.match(t, /rating/)
  assert.match(t, /outage/)
  assert.doesNotMatch(t, /branch_status|16-17-1|\bset\b/, 'no op names or keys on screen')
  assert.match(root.querySelector('.edit-item .item-main')!.getAttribute('title') ?? '', /16-17-1/, 'the key is one hover away')
  fire(byText(root, 'button', /Copy as CLI/), 'click')
  await until(() => copied.length === 1, 'the first copy')
  assert.equal(root.querySelector('.edits-cmd'), null, 'no command block')
  assert.doesNotMatch(text(root), /chatlmp/)
  assert.ok(S.toasts.value.some((x) => /copied/.test(x.text)), 'a toast says it was copied')
  // an undo later, the next copy asks again: nothing from before is reused
  S.history.value = { ...S.history.value, undo: S.history.value.undo.slice(0, 1), version: 3 }
  await settle()
  fire(byText(root, 'button', /Copy as MCP/), 'click')
  await until(() => copied.length === 2, 'the second copy')
  assert.equal(seen.filter((r) => r.path.endsWith('/reproduce')).length, 2)
  assert.match(copied[1], /"n": 2/)
  assert.doesNotMatch(text(root), /"name"/)
}

export async function test_the_lab_settings_warning_follows_a_copy_that_worked_only() {
  openSmall()
  const S = await import('../src/store')
  S.history.value = { undo: [entry('Open A – B', { op: 'branch_status', branch: 0, on: false })], redo: [], version: 1 }
  let refuse = true
  const real = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  Object.defineProperty(globalThis, 'navigator', { configurable: true, writable: true,
    value: { userAgent: 'unit', clipboard: { writeText: async () => { if (refuse) throw new Error('denied') } } } })
  try {
    mockFetch((r) => (r.path.endsWith('/reproduce')
      ? { body: { command: 'dc', case: 'unit', edits: [], cli: 'chatlmp dc --case unit', mcp: { name: 'dc', arguments: {} }, notes: ['a Lab setting'] } }
      : { body: {} }))
    const { EditActions } = await import('../src/ui/edit-list')
    const root = mount(<EditActions />)
    await settle()
    fire(byText(root, 'button', /Copy as CLI/), 'click')
    await until(() => S.copyFallback.value, 'the copy dialog')
    assert.equal(S.copyFallback.value!.text, 'chatlmp dc --case unit')
    await settle()
    assert.ok(!S.toasts.value.some((x) => /Lab setting/.test(x.text)), 'no Lab warning after a refused copy')
    S.copyFallback.value = null
    refuse = false
    fire(byText(root, 'button', /Copy as CLI/), 'click')
    await until(() => S.toasts.value.some((x) => /Lab setting/.test(x.text)), 'the Lab warning after a copy that worked')
  } finally {
    if (real) Object.defineProperty(globalThis, 'navigator', real)
    else delete (globalThis as { navigator?: unknown }).navigator
  }
}

export async function test_outage_list_says_unrated_and_branch() {
  openSmall()
  const S = await import('../src/store')
  const net = S.network.value!
  S.network.value = { ...net, branches: { ...net.branches, rate: [0, 100, 100, 100] } }
  S.wstate.value = { ...S.wstate.value!, branch_on: [0, 1, 1, 1] }
  mockFetch(() => ({ body: {} }))
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const Panel = getTool('outage')!.Panel
  const root = mount(<Panel />)
  await settle()
  assert.match(text(root.querySelector('.item-s')), /unrated/)
  assert.doesNotMatch(text(root), /0 MVA/)
  S.wstate.value = { ...S.wstate.value!, branch_on: [1, 1, 1, 1] }
  await settle()
  assert.ok(byText(root, 'button', /Open the most loaded branch/), 'the action names what it opens')
}
