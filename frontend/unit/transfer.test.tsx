// The Transfer tool's results always describe the source and sink it shows. Changing an end in its picker
// computes the PTDF of the new pair (as a map pick does), a reply for an earlier pair never lands over a later one,
// and an FCITC run for another pair is not shown under the new pair's labels.
import assert from 'node:assert/strict'
import { openSmall, ptdf } from './fixtures'
import { fire, mockFetch, mount, scaleTimers, settle, text, until, type Reply, type Request } from './helpers'

const NORTH = { kind: 'area', id: 1, label: 'NORTH' }
const SOUTH = { kind: 'area', id: 2, label: 'SOUTH' }

async function panel() {
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const Panel = getTool('transfer')!.Panel
  return mount(<Panel />)
}

const ptdfReply = (r: Request): Reply => ({ body: ptdf(`area ${r.body.source.id}`, `Limit for area ${r.body.source.id}`) })

function pickSource(root: ReturnType<typeof mount>, id: string) {
  const sel = root.querySelector('select[aria-label="Source area"]') as unknown as { value: string }
  sel.value = id
  fire(root.querySelector('select[aria-label="Source area"]'), 'change')
}

export async function test_changing_the_source_area_recomputes_the_ptdf() {
  openSmall()
  const S = await import('../src/store')
  S.transferEnds.value = { source: NORTH, sink: SOUTH }
  S.ptdf.value = ptdf('NORTH', 'Limit for area 1')
  const seen = mockFetch((r) => (r.path.endsWith('/ptdf') ? ptdfReply(r) : { body: {} }))
  const root = await panel()
  assert.match(text(root), /Limit for area 1/)
  pickSource(root, '3')
  await settle()
  assert.deepEqual(seen.filter((r) => r.path.endsWith('/ptdf')).map((r) => `${r.body.source.kind}:${r.body.source.id}`), ['area:3'],
    'the new pair is computed')
  assert.doesNotMatch(text(root), /Limit for area 1/, "the old pair's first limit is gone")
  assert.match(text(root), /Limit for area 3/)
}

export async function test_a_late_reply_for_an_earlier_pair_is_dropped() {
  openSmall()
  const S = await import('../src/store')
  S.transferEnds.value = { source: NORTH, sink: SOUTH }
  S.ptdf.value = ptdf('NORTH', 'Limit for area 1')
  let releaseEast: () => void = () => {}
  mockFetch((r) => {
    if (!r.path.endsWith('/ptdf')) return { body: {} }
    if (r.body.source.id === 3) return new Promise<Reply>((ok) => { releaseEast = () => ok(ptdfReply(r)) })
    return ptdfReply(r)
  })
  const root = await panel()
  pickSource(root, '3') // EAST: its reply is held back
  await settle()
  pickSource(root, '2') // then SOUTH as the source, answered at once
  await settle()
  releaseEast()
  await settle()
  assert.match(text(root), /Limit for area 2/)
  assert.doesNotMatch(text(root), /Limit for area 3/, "EAST's late reply does not replace the pair on screen")
}

export async function test_a_failed_ptdf_leaves_no_other_pairs_result() {
  openSmall()
  const S = await import('../src/store')
  S.transferEnds.value = { source: NORTH, sink: SOUTH }
  S.ptdf.value = ptdf('NORTH', 'Limit for area 1')
  mockFetch((r) => (r.path.endsWith('/ptdf') ? { status: 500, body: { detail: 'solver failed' } } : { body: {} }))
  const root = await panel()
  pickSource(root, '3')
  await settle()
  assert.doesNotMatch(text(root), /Limit for area 1/, "NORTH's limit is not shown as EAST's")
}

export async function test_an_fcitc_run_for_another_pair_is_not_shown() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const H = await import('../src/tools/transfer-api')
  S.transferEnds.value = { source: NORTH, sink: SOUTH }
  S.ptdf.value = ptdf('NORTH', 'Limit for area 1')
  const done = { job: { kind: 'atc', state: 'done', done: 4, total: 4, phase: '', error: null, version: 0, elapsed_s: 1 },
    result: { state: 'done', counts: { monitored: 4, contingencies: 4, skipped: {} }, directions: [{ index: 0, label: 'NORTH → SOUTH', fcitc: 2468, pairs: 1,
      limiters: [], source: NORTH, sink: SOUTH, pre_existing: { count: 0, rows: [] }, timings: {} }] } }
  mockFetch((r) => (r.path.endsWith('/atc/jobs') ? { body: done } : r.path.endsWith('/ptdf') ? ptdfReply(r) : { body: {} }))
  await H.runAtc([{ source: { kind: 'area', id: 1 }, sink: { kind: 'area', id: 2 } }])
  await until(() => H.atc.value, 'the FCITC result')
  const root = await panel()
  assert.match(text(root), /2,468 MW/)
  pickSource(root, '3')
  await settle()
  assert.doesNotMatch(text(root), /2,468 MW/, "NORTH → SOUTH's FCITC is not shown under EAST")
  assert.match(text(root), /source or sink changed/i)
}

export async function test_a_picked_limiter_leaves_the_map_when_the_ends_change() {
  // a limiter picked from NORTH → SOUTH's FCITC draws that pair's post-contingency flows on the map; once the source
  // is EAST the result is hidden, and its flows must not stay on the map under the new pair
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const H = await import('../src/tools/transfer-api')
  const A = await import('../src/actions')
  S.transferEnds.value = { source: NORTH, sink: SOUTH }
  const row = { element: 'L1', branch: 3, kv: 345, interface: false, contingency: 'L2', contingency_id: 4, ctg_branches: [4],
    ctg_gens: [], p0: 10, limit: 100, headroom: 90, rank: 1, mw: 900, otdf: 0.1, ptdf: 0.1, status: 'binding', ac: null }
  const done = { job: { kind: 'atc', state: 'done', done: 4, total: 4, phase: '', error: null, version: 0, elapsed_s: 1 },
    result: { state: 'done', counts: { monitored: 4, contingencies: 4, skipped: {} }, directions: [{ index: 0, label: 'NORTH → SOUTH', fcitc: 900, pairs: 1,
      limiters: [row], source: NORTH, sink: SOUTH, pre_existing: { count: 0, rows: [] }, timings: {} }] } }
  mockFetch((r) => (r.path.endsWith('/atc/jobs') ? { body: done }
    : r.path.includes('/atc/') ? { body: { p: [1, 2], loading: [0.1, 0.2], mw: 900, label: 'L2' } }
      : r.path.endsWith('/ptdf') ? ptdfReply(r) : { body: {} }))
  await H.runAtc([{ source: { kind: 'area', id: 1 }, sink: { kind: 'area', id: 2 } }])
  await until(() => H.atc.value, 'the FCITC result')
  await H.pickAtc(0, 1)
  assert.ok(H.atcPick.value && S.pairHighlight.value && S.override.value, 'the pick is drawn on the map')
  await A.setTransferEnds({ source: { kind: 'area', id: 3, label: 'EAST' } }, true)
  await settle()
  assert.equal(H.atcPick.value, null)
  assert.equal(S.pairHighlight.value, null)
  assert.equal(S.override.value, null)
}

// The AC search has a `not_located` result, with the bracket the limit lies in; its chip once showed only the bare
// label, so a search that ran out of solves read as no answer at all.
export async function test_an_ac_search_that_ran_out_of_solves_shows_its_bracket() {
  const { acText } = await import('../src/tools/transfer-api')
  assert.equal(acText({ status: 'not_located', mw: 401.2, solves: 12, bracket: [401.2, 452.8] }), 'AC not located: 401–453 MW')
  assert.equal(acText({ status: 'not_located', mw: 1550, solves: 3, bracket: [1550, null] }), 'AC not located: over 1,550 MW')
  assert.equal(acText({ status: 'not_located', mw: null, solves: 12 }), 'AC not located')
  assert.equal(acText({ status: 'converged', mw: 424.4, solves: 5 }), 'AC 424 MW')
  assert.equal(acText({ status: 'collapse', mw: 380, solves: 9 }), 'AC collapse 380 MW')
  assert.equal(acText({ status: 'not_reached', mw: null, solves: 9 }), 'AC not reached')
}
