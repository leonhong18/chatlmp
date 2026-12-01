// The Runs page keeps ids, paths, command lines, MCP JSON and raw field names off screen: rows are titled by case and
// what they hold, the detail pane copies its command instead of printing it, and the hours table reads as people name
// it. A refused clipboard opens a dialog with the text to copy by hand, never a toast that prints it; errors, tune
// results and transfer titles read as words.
import assert from 'node:assert/strict'
import type { CaseInfo } from '../src/api'
import { byText, fire, mockFetch, mount, settle, text, until } from './helpers'

const T = Date.UTC(2026, 9, 26, 12) / 1000
const base = { updated: T, progress: null, error: null }
const tsRow = { ...base, id: 'ts-3421069034f1', kind: 'timeseries', command: 'timeseries', state: 'done', case: 'texas2k',
  label: '2026-10-10 · texas2k-day.csv', cli: 'chatlmp timeseries --case texas2k --inputs texas2k-day.csv', created: T + 60, elapsed_s: 3.4 }
const snapRow = { ...base, id: 'd35d8baeae2d', kind: 'snapshot', command: 'snapshot', state: 'saved', case: 'ieee118', label: null,
  cli: 'chatlmp opf --snapshot d35d8baeae2d', created: T, elapsed_s: null, edit_count: 1, snapshot: 'd35d8baeae2d' }
const MCP = { tool: 'chatlmp_timeseries', arguments: { case: 'texas2k' } }
const DETAIL: Record<string, unknown> = {
  [tsRow.id]: { ...tsRow, inputs: { case: 'texas2k' }, reproduce: tsRow.cli, same_run: true, mcp: MCP, open: { available: true }, next: [],
    edit_lines: [], provenance: { tool: { name: 'chatlmp', version: '0.1.0', engine: 'kernel' }, case: { id: 'texas2k', fingerprint: 'e7bb837ea4d2' },
      run: '0123456789abcdef' },
    summary: { status: 'done', dir: '/data/runs/ts-3421069034f1' },
    table: { name: 'hours', total: 24, rows: [{ ts: '2026-10-10T01', status: 'Optimal', certified: true, lambda: 24.64, lmp_median: 24.7,
      penalty_load_share: 0.125, lmp_load_weighted: 24.64 }] } },
  [snapRow.id]: { ...snapRow, inputs: null, reproduce: "chatlmp snapshot create --case ieee118 --edit 'branch_rating branch=0 mva=2212.0 which=a'",
    same_run: true, mcp: { tool: 'chatlmp_snapshot_create', arguments: { case: 'ieee118' } }, open: { available: true }, next: [],
    edit_lines: ['branch_rating branch=0 mva=2212.0 which=a'], provenance: { case: { id: 'ieee118', fingerprint: 'e7bb837ea4d2' }, snapshot: 'd35d8baeae2d' } },
}
const INDEX = { runs: [tsRow, snapRow], total: 2, matched: 2, counts: { kind: { timeseries: 1, snapshot: 1 }, state: { done: 1, saved: 1 } },
  cases: ['texas2k', 'ieee118'], kinds: { timeseries: 'Time series', snapshot: 'Snapshot' }, active: 0, root: '/data/runs',
  examples: ['chatlmp n1 --case texas2k --detach'] }
const AGENT = { name: 'Chat LMP', command: 'chatlmp', mcp_server: 'chatlmp', cli: 'uv run --directory REPO chatlmp', mcp_add: 'claude mcp add chatlmp',
  mcp_json: {}, start: '', examples: [], docs: '', data: '', agent_data: '' }
const CASES = [{ id: 'texas2k', title: 'Texas 2000-bus' }, { id: 'ieee118', title: 'IEEE 118-bus' }] as CaseInfo[]

/** The clipboard: `refuse` makes it throw, as a browser without the permission does. */
function clipboard(refuse = false) {
  const wrote: string[] = []
  Object.defineProperty(globalThis, 'navigator', { configurable: true, writable: true, value: { userAgent: 'unit', clipboard: {
    writeText: async (t: string) => { if (refuse) throw new Error('denied'); wrote.push(t) } } } })
  return wrote
}

async function setUp() {
  const S = await import('../src/store')
  S.cases.value = CASES
  mockFetch((r) => {
    if (r.path === '/api/agent') return { body: AGENT }
    if (r.path.startsWith('/api/runs?')) return { body: INDEX }
    const id = decodeURIComponent(r.path.split('/')[3].split('?')[0])
    return DETAIL[id] ? { body: DETAIL[id] } : { status: 404, body: { detail: 'no such run' } }
  })
  await import('../src/pages/runs')
  const { getPage } = await import('../src/pages/registry')
  const Page = getPage('runs')!.Page
  const root = mount(<Page />)
  await until(() => root.querySelector('.run-detail-body'), 'the first run\'s detail')
  await settle()
  return { root, S }
}

// nothing a person reads may carry these (attributes, such as a hover title, may)
const OFF_SCREEN = [/ts-3421069034f1/, /d35d8baeae2d/, /e7bb837ea4d2/, /0123456789abcdef/, /\/data\/runs/, /chatlmp/, /--case/, /--snapshot/,
  /branch_rating/, /\blambda\b/, /lmp_median/, /penalty_load_share/, /lmp_load_weighted/, /2026-10-10T01/, /\bieee118\b/, /"tool"/]

function assertMinimal(root: ReturnType<typeof mount>) {
  const t = text(root)
  for (const re of OFF_SCREEN) assert.doesNotMatch(t, re, `on screen: ${re}`)
  assert.equal(root.querySelectorAll('pre').length, 0, 'no command or JSON block')
  assert.equal(root.querySelectorAll('code').length, 0, 'no inline command')
}

export async function test_the_runs_page_shows_titles_not_ids() {
  clipboard()
  const { root } = await setUp()
  assertMinimal(root)
  assert.doesNotMatch(text(root.querySelector('.page-kicker')), /people ran/, 'UI tool runs are not listed: the header does not claim them')
  const rows = root.querySelectorAll('.runs-tbl tbody tr')
  assert.deepEqual(rows.map((r) => text(r.querySelector('.run-case'))), ['Texas 2000-bus', 'IEEE 118-bus'], 'case titles, not ids')
  assert.equal(text(rows[1].querySelector('.run-name b')), 'IEEE 118-bus · 1 edit', 'a snapshot by its case and what it holds')
  assert.match(text(rows[1].querySelector('.run-name small')), /^Saved Oct 26, \d\d:\d\d$/)
  assert.equal(rows[0].querySelector('.run-name small'), null, 'no id under a job\'s title')
  assert.equal(rows[0].querySelector('.run-name')!.getAttribute('title'), tsRow.id, 'the id stays one hover away')
}

export async function test_the_detail_pane_copies_instead_of_printing() {
  const wrote = clipboard()
  const { root, S } = await setUp()
  const pane = root.querySelector('.run-detail-body')!
  assert.equal(pane.getAttribute('data-id'), tsRow.id)
  assert.match(text(pane.querySelector('.run-h')), /Texas 2000-bus/)
  assert.doesNotMatch(text(pane), /Runs it again|As an MCP tool call|Inputs|Run hash/, 'the reproduce, MCP and input blocks are gone')
  const heads = pane.querySelectorAll('th').map((th) => text(th))
  assert.deepEqual(heads, ['Hour', 'Status', 'Certified', 'λ ($/MWh)', 'Median LMP', 'Load on penalty', 'Load-weighted LMP'])
  const cells = pane.querySelectorAll('tbody td').map((td) => text(td))
  assert.equal(cells[0], 'Oct 10, 01:00', 'an hour as people write it')
  assert.equal(cells[2], 'yes')
  assert.equal(cells[5], '12.5%', 'a share in percent')
  assert.doesNotMatch(text(pane.querySelector('.run-kv')), /Dir|\//, 'no storage folder')

  fire(byText(pane, 'button', /^Copy command$/), 'click')
  await settle()
  assert.deepEqual(wrote, [`uv run --directory REPO chatlmp ${tsRow.cli.slice('chatlmp '.length)}`], 'the command runs from any directory')
  assert.deepEqual(S.toasts.value.map((x) => x.text), ['Command copied'])
  fire(byText(pane, 'button', /^Copy as MCP call$/), 'click')
  await settle()
  assert.deepEqual(JSON.parse(wrote[1]), { name: MCP.tool, arguments: MCP.arguments }, 'an MCP tools/call: name and arguments, as the edit list copies')
  assertMinimal(root)
}

export async function test_a_snapshot_detail_names_its_case_and_edits() {
  clipboard()
  const { root } = await setUp()
  fire(root.querySelector(`.runs-tbl tbody tr[data-id=${snapRow.id}]`), 'click')
  await until(() => root.querySelector(`.run-detail-body[data-id=${snapRow.id}]`), 'the snapshot\'s detail')
  const pane = root.querySelector('.run-detail-body')!
  assert.equal(text(pane.querySelector('.run-title')), 'IEEE 118-bus · 1 edit')
  assert.match(text(pane.querySelector('.run-edits')), /^1 edit on IEEE 118-bus/)
  assert.match(text(pane.querySelector('.run-kv')), /CaseIEEE 118-bus$/, 'provenance names the case, without its fingerprint or snapshot id')
  assertMinimal(root)
}

// A run's results are its case's: the notice that case carries (from the case list) goes with them, whole, whichever
// case is open in the network view.
export async function test_a_runs_detail_shows_its_cases_notice() {
  clipboard()
  const words = 'Test notice: a made-up grid, not a real one. Its prices are placeholders; do not trade on them.'
  const { root, S } = await setUp()
  S.cases.value = CASES.map((c) => (c.id === 'texas2k' ? { ...c, notice: words } : c))
  await settle()
  const note = root.querySelector('.run-detail-body [role="note"]')
  assert.ok(note, 'the first run is on a case with a notice: the detail shows it')
  assert.equal(text(note), words, 'the whole text')
  fire(root.querySelector(`.runs-tbl tbody tr[data-id=${snapRow.id}]`), 'click')
  await until(() => root.querySelector(`.run-detail-body[data-id=${snapRow.id}]`), 'the snapshot\'s detail')
  assert.equal(root.querySelector('.run-detail-body [role="note"]'), null, 'a run on a case without one shows none')
  assertMinimal(root)
}

export async function test_a_refused_clipboard_offers_the_text_in_a_dialog() {
  clipboard(true)
  const S = await import('../src/store')
  const A = await import('../src/actions')
  const { CopyDialog } = await import('../src/ui/copy-dialog')
  const root = mount(<CopyDialog />)
  const secret = 'claude mcp add chatlmp -- uv run --directory /some/where chatlmp mcp'
  // the text may still be on its way (a server reply): it is offered once it is here
  assert.equal(await A.copy(Promise.resolve(secret), 'MCP connect line'), false)
  await settle()
  assert.deepEqual(S.toasts.value, [], 'never a toast that prints the text')
  const dlg = root.querySelector('[role=dialog]')!
  assert.ok(dlg, 'a dialog opens')
  assert.equal(dlg.getAttribute('aria-modal'), 'true')
  assert.equal(text(root.querySelector(`#${dlg.getAttribute('aria-labelledby')}`)), 'MCP connect line')
  assert.match(text(dlg), /Copy it with ⌘C \/ Ctrl\+C/)
  const area = root.querySelector('textarea')!
  assert.equal((area as unknown as { value?: string }).value ?? area.getAttribute('value'), secret, 'the text, to copy by hand')
  assert.ok(area.hasAttribute('readonly') || (area as unknown as { readOnly?: boolean }).readOnly, 'read-only')
  assert.equal(area.getAttribute('aria-label'), 'MCP connect line')
  assert.equal((document as unknown as { activeElement: unknown }).activeElement, area, 'focus is on the text')
  fire(area, 'keydown', { key: 'Escape' })
  await settle()
  assert.equal(root.querySelector('[role=dialog]'), null, 'Esc closes it')
  assert.equal(S.copyFallback.value, null)
  // a reply that failed (and said so) leaves nothing to copy: no dialog
  assert.equal(await A.copy(Promise.resolve(null), 'Command'), false)
  await settle()
  assert.equal(root.querySelector('[role=dialog]'), null)
}

export async function test_run_errors_tune_keys_and_transfer_titles_read_as_words() {
  clipboard()
  const S = await import('../src/store')
  S.cases.value = CASES
  const failed = { ...base, id: 'tu-0123456789ab', kind: 'tune', command: 'tune', state: 'failed', case: 'texas2k', label: null, cli: null,
    created: T, elapsed_s: 1, error: 'no hours in 2026-10-11T01..2026-10-11T24 (--start 2026-10-11)' }
  const atc = { ...base, id: 'atc-0123456789ab', kind: 'atc', command: 'atc', state: 'done', case: 'texas2k', label: 'bus:12 → area:3', cli: null,
    created: T, elapsed_s: 1 }
  const sys = { ...atc, id: 'atc-0123456789ac', label: 'zone:Far West → system:None' }
  const detail = { ...failed, inputs: null, reproduce: null, same_run: null, mcp: null, open: { available: false }, next: [], edit_lines: [], provenance: null,
    error_detail: { code: 'invalid_input', message: 'no hours in 2026-10-11T01..2026-10-11T24 (--start 2026-10-11)', fix: '`chatlmp schema tune` lists the inputs' },
    tune: { status: 'failed', method: 'grid', evaluations: 3, cache_hits: 0, trace: [], best: { objective: 1, params: { load_scale: 1.1 }, metrics: { lmp_median: 24 } } } }
  mockFetch((r) => {
    if (r.path === '/api/agent') return { body: AGENT }
    if (r.path.startsWith('/api/runs?')) return { body: { ...INDEX, runs: [failed, atc, sys], total: 3, matched: 3,
      counts: { kind: { tune: 1, atc: 2 }, state: { failed: 1, done: 2 } }, kinds: { tune: 'Tune', atc: 'Transfer' } } }
    return { body: detail }
  })
  await import('../src/pages/runs')
  const { getPage } = await import('../src/pages/registry')
  const Page = getPage('runs')!.Page
  const root = mount(<Page />)
  await until(() => root.querySelector('.run-detail-body'), 'the first run\'s detail')
  await settle()
  const rows = root.querySelectorAll('.runs-tbl tbody tr')
  assert.equal(text(rows[0].querySelector('.run-name small')), 'no hours in 2026-10-11 HE 01 to 2026-10-11 HE 24', 'no CLI flag under the title')
  assert.equal(text(rows[1].querySelector('.run-name b')), 'Bus 12 → Area 3')
  assert.equal(text(rows[2].querySelector('.run-name b')), 'Zone Far West → System')
  const pane = root.querySelector('.run-detail-body')!
  const err = text(pane.querySelector('.error-state'))
  assert.match(err, /The run failed/)
  assert.doesNotMatch(err, /invalid_input|--start|chatlmp|schema/, 'no error code, flag or command')
  const kv = text(pane.querySelector('.run-kv'))
  assert.match(kv, /Load scale/)
  assert.match(kv, /Median LMP/)
  assert.doesNotMatch(kv, /load_scale|lmp_median/)
}

/** A run whose dispatch relaxed branch limits at their penalty never reads as a plain success: a sweep's scenario says
 * "relaxed" (its status label on hover) under a note that the chart leaves it out, and a tune counts its relaxed
 * evaluations and says when its best point is one. */
export async function test_relaxed_sweep_scenarios_and_tune_points_are_said() {
  clipboard()
  const S = await import('../src/store')
  S.cases.value = CASES
  const sw = { ...base, id: 'sw-0123456789ab', kind: 'sweep', command: 'sweep.run', state: 'done', case: 'texas2k', label: null, cli: null,
    created: T + 60, elapsed_s: 1 }
  const tu = { ...base, id: 'tu-0123456789ab', kind: 'tune', command: 'tune', state: 'done', case: 'texas2k', label: null, cli: null,
    created: T, elapsed_s: 1 }
  const common = { inputs: null, reproduce: null, same_run: null, mcp: null, open: { available: false }, next: [], edit_lines: [], provenance: null }
  const details: Record<string, unknown> = {
    [sw.id]: { ...sw, ...common, sweep: { name: 'corridor', solve: 'opf', design: { kind: 'grid', scenarios: 2, parameters: [{ name: 'rating', type: 'float' }] },
      columns: { 'opf.lambda': 'opf_lambda' }, scenarios_done: 2, relaxed: 1,
      note: '1 scenario relaxed branch limits at their penalty, so its prices carry it: the chart and the metric summary leave it out (status "relaxed" below)',
      chart: null, scenarios: [{ scenario: 0, rating: 5, status: 'relaxed', status_label: 'Optimal (1 limit relaxed at penalty)' },
        { scenario: 1, rating: 500, status: 'ok' }] } },
    [tu.id]: { ...tu, ...common, tune: { status: 'converged', method: 'brent', message: 'converged', evaluations: 4, cache_hits: 0, relaxed: 2, trace: [],
      objective: null, parameters: ['rating'],
      best: { objective: 1, params: { rating: 5 }, metrics: {}, snapshot: 's', status: 'relaxed', relaxed_limits: 1,
        status_label: 'Optimal (1 limit relaxed at penalty)' } } },
  }
  mockFetch((r) => {
    if (r.path === '/api/agent') return { body: AGENT }
    if (r.path.startsWith('/api/runs?')) return { body: { ...INDEX, runs: [sw, tu], total: 2, matched: 2,
      counts: { kind: { sweep: 1, tune: 1 }, state: { done: 2 } }, kinds: { sweep: 'Sweep', tune: 'Tune' } } }
    const id = decodeURIComponent(r.path.split('/')[3].split('?')[0])
    return { body: details[id] }
  })
  await import('../src/pages/runs')
  const { getPage } = await import('../src/pages/registry')
  const Page = getPage('runs')!.Page
  const root = mount(<Page />)
  await until(() => root.querySelector('.run-scen'), 'the sweep\'s scenarios')
  await settle()
  const pane = root.querySelector('.run-detail-body')!
  assert.match(text(pane), /relaxed branch limits at their penalty/)
  const cells = root.querySelectorAll('.run-scen tbody tr td.l')
  assert.equal(text(cells[0]), 'relaxed', 'not "ok"')
  assert.equal(cells[0].getAttribute('title'), 'Optimal (1 limit relaxed at penalty)')
  assert.equal(text(cells[1]), 'ok')
  fire(root.querySelector(`.runs-tbl tbody tr[data-id=${tu.id}]`), 'click')
  await until(() => root.querySelector('.run-relaxed'), 'the tune\'s best-point note')
  const t = text(root.querySelector('.run-detail-body')!)
  assert.match(t, /2 relaxed/)
  assert.match(text(root.querySelector('.run-relaxed')), /^The best point is Optimal \(1 limit relaxed at penalty\): its prices carry that penalty/)
}
