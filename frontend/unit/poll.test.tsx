// The job poll loops (N-1, transfer capability, hosting, time series). A poll that fails once (a dropped
// connection, a server hiccup) must not end the loop: it is retried, the job is followed to its end. A poll that keeps
// failing ends the loop with the failure on the panel and a Resume that picks the job up again, never a panel that
// reads "running" for ever.
import assert from 'node:assert/strict'
import { ctg, openSmall, ptdf, tsJob, tsResult } from './fixtures'
import { byText, fire, mockFetch, mount, scaleTimers, settle, text, until, type Reply, type Request } from './helpers'

async function tools() {
  await import('../src/tools')
  return (await import('../src/tools/registry')).getTool
}

const current = (r: Request, tail: string) => r.method === 'GET' && r.path.includes(tail)

// ---- N-1 (actions.ts) ---------------------------------------------------------------------------------------------
export async function test_n1_poll_survives_one_failed_poll() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const A = await import('../src/actions')
  let polls = 0
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/contingency/jobs')) return { body: ctg('running') }
    if (current(r, '/contingency/jobs/current')) return ++polls === 1 ? 'network-error' : { body: ctg('done', [], 4) }
    return { body: {} }
  })
  await A.runContingency(1000000)
  await until(() => S.ctg.value?.job?.state === 'done', 'the N-1 job to be followed to its end after one failed poll')
  assert.equal(S.ctgProgress.value, null)
}

export async function test_n1_poll_that_keeps_failing_says_so_and_resumes() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const A = await import('../src/actions')
  const getTool = await tools()
  let down = true
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/contingency/jobs')) return { body: ctg('running') }
    if (current(r, '/contingency/jobs/current')) return down ? 'network-error' : { body: ctg('done', [], 4) }
    return { body: {} }
  })
  const Panel = getTool('contingency')!.Panel
  const root = mount(<Panel />)
  void A.runContingency(1000000)
  await until(() => root.querySelector('[role=alert]'), 'the panel to say it lost the N-1 job')
  assert.match(text(root.querySelector('[role=alert]')), /lost contact/i)
  assert.notEqual(getTool('contingency')!.status!().tone, 'busy', 'a lost job is not shown as running')
  down = false
  fire(byText(root, 'button', /^Resume$/), 'click')
  await until(() => S.ctg.value?.job?.state === 'done', 'Resume to follow the job to its end')
  await settle()
  assert.equal(root.querySelector('[role=alert]'), null)
}

// ---- transfer capability and hosting (tools/transfer-api.ts) -----------------------------------------------------
const atcDone = { job: { kind: 'atc', state: 'done', done: 4, total: 4, phase: '', error: null, version: 0, elapsed_s: 1 },
  result: { state: 'done', counts: { monitored: 4, contingencies: 4, skipped: {} }, directions: [{ index: 0, label: 'NORTH → SOUTH', fcitc: 900, pairs: 1,
    limiters: [], source: { kind: 'area', id: 1, label: 'NORTH' }, sink: { kind: 'area', id: 2, label: 'SOUTH' }, pre_existing: { count: 0, rows: [] }, timings: {} }] } }
const atcRunning = { job: { ...atcDone.job, state: 'running', done: 1 } }

export async function test_fcitc_poll_survives_one_failed_poll() {
  openSmall()
  scaleTimers(0)
  const H = await import('../src/tools/transfer-api')
  let polls = 0
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/atc/jobs')) return { body: atcRunning }
    if (current(r, '/atc/jobs/current')) return ++polls === 1 ? { status: 502, body: { detail: 'Bad gateway' } } : { body: atcDone }
    return { body: {} }
  })
  await H.runAtc([{ source: { kind: 'area', id: 1 }, sink: { kind: 'area', id: 2 } }])
  await until(() => H.atc.value, 'the FCITC result after one failed poll')
  assert.equal(H.atcJob.value?.state, 'done')
}

export async function test_fcitc_poll_that_keeps_failing_says_so_and_resumes() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const H = await import('../src/tools/transfer-api')
  const getTool = await tools()
  S.transferEnds.value = { source: { kind: 'area', id: 1, label: 'NORTH' }, sink: { kind: 'area', id: 2, label: 'SOUTH' } }
  S.ptdf.value = ptdf('NORTH', 'A – B')
  let down = true
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/atc/jobs')) return { body: atcRunning }
    if (current(r, '/atc/jobs/current')) return down ? 'network-error' : { body: atcDone }
    return { body: {} }
  })
  const Panel = getTool('transfer')!.Panel
  const root = mount(<Panel />)
  fire(byText(root, 'button', /Compute FCITC/), 'click')
  await until(() => root.querySelector('[role=alert]'), 'the panel to say it lost the FCITC job')
  assert.match(text(root.querySelector('[role=alert]')), /lost contact/i)
  down = false
  fire(byText(root, 'button', /^Resume$/), 'click')
  await until(() => H.atc.value, 'Resume to fetch the FCITC result')
  await settle()
  assert.equal(root.querySelector('[role=alert]'), null)
  assert.match(text(root), /900 MW/)
}

const hostDone = { job: { kind: 'hosting', state: 'done', done: 4, total: 4, phase: '', error: null, version: 0, elapsed_s: 1 },
  result: { state: 'done', balance: 'gen', max_mw: 3000, buses: [0, 1],
    counts: { candidates: 2, monitored: 4, contingencies: 4, skipped: {}, near_pairs: 0, refined: 0, pre_existing: 0 }, timings: { total_ms: 5 },
    gen: { mw: [500, 700], capped: [false, false], element: [0, 1], contingency: [-1, -1], tdf: [0.5, 0.5], median: 600, capped_count: 0, top: [], ac: [] },
    load: { mw: [400, 300], capped: [false, false], element: [0, 1], contingency: [-1, -1], tdf: [0.5, 0.5], median: 350, capped_count: 0, top: [], ac: [] },
    elements: {}, contingencies: {} } }
const hostRunning = { job: { ...hostDone.job, state: 'running', done: 1 } }

export async function test_hosting_poll_survives_one_failed_poll() {
  openSmall()
  scaleTimers(0)
  const H = await import('../src/tools/transfer-api')
  let polls = 0
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/hosting/jobs')) return { body: hostRunning }
    if (current(r, '/hosting/jobs/current')) return ++polls === 1 ? 'network-error' : { body: hostDone }
    return { body: {} }
  })
  await H.runHosting()
  await until(() => H.hosting.value, 'the hosting result after one failed poll')
}

export async function test_hosting_poll_that_keeps_failing_says_so_and_resumes() {
  openSmall()
  scaleTimers(0)
  const H = await import('../src/tools/transfer-api')
  const getTool = await tools()
  let down = true
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/hosting/jobs')) return { body: hostRunning }
    if (current(r, '/hosting/jobs/current')) return down ? 'network-error' : { body: hostDone }
    return { body: {} }
  })
  const Panel = getTool('hosting')!.Panel
  const root = mount(<Panel />)
  void H.runHosting()
  await until(() => root.querySelector('[role=alert]'), 'the panel to say it lost the hosting job')
  assert.match(text(root.querySelector('[role=alert]')), /lost contact/i)
  assert.notEqual(getTool('hosting')!.status!().tone, 'busy', 'a lost job is not shown as running')
  down = false
  fire(byText(root, 'button', /^Resume$/), 'click')
  await until(() => H.hosting.value, 'Resume to fetch the hosting result')
  await settle()
  assert.equal(root.querySelector('[role=alert]'), null)
}

// ---- time series (tools/timeseries-api.ts, tools/timeseries.tsx) --------------------------------------------------
function tsRoutes(job: (r: Request) => Reply) {
  return mockFetch((r): Reply => {
    if (r.path === '/api/timeseries/inputs') return { body: { providers: [], sample: null, coupling: 'none' } }
    if (r.method === 'POST' && r.path.endsWith('/timeseries/jobs')) return { body: tsJob('running') }
    if (r.path.includes('/hours/')) return { body: { ts: r.path.split('/hours/')[1].split('?')[0], lmp: [], congestion: [], p: [], loading: [], mu: [], off: [], pairs: [], pairs_total: 0 } }
    if (r.method === 'GET' && r.path.startsWith('/api/timeseries/jobs/')) return job(r)
    return { body: {} }
  })
}

export async function test_timeseries_poll_survives_one_failed_poll() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const getTool = await tools()
  const { runTimeseries } = await import('../src/tools/timeseries')
  S.activeTool.value = 'timeseries'
  let polls = 0
  tsRoutes(() => (++polls === 1 ? 'network-error' : { body: tsJob('done', tsResult()) }))
  await runTimeseries()
  await until(() => getTool('timeseries')!.status!().tone === 'ok', 'the run to be followed to its end after one failed poll')
}

export async function test_timeseries_poll_that_keeps_failing_says_so_and_resumes() {
  openSmall()
  scaleTimers(0)
  const S = await import('../src/store')
  const getTool = await tools()
  const { runTimeseries } = await import('../src/tools/timeseries')
  S.activeTool.value = 'timeseries'
  let down = true
  tsRoutes(() => (down ? { status: 503, body: { detail: 'Service unavailable' } } : { body: tsJob('done', tsResult()) }))
  const Panel = getTool('timeseries')!.Panel
  const root = mount(<Panel />)
  void runTimeseries()
  await until(() => root.querySelector('[role=alert]'), 'the panel to say it lost the run')
  assert.match(text(root.querySelector('[role=alert]')), /lost contact/i)
  assert.notEqual(getTool('timeseries')!.status!().tone, 'busy', 'a lost run is not shown as running')
  down = false
  fire(byText(root, 'button', /^Resume$/), 'click')
  await until(() => getTool('timeseries')!.status!().tone === 'ok', 'Resume to follow the run to its end')
  await settle()
  assert.equal(root.querySelector('[role=alert]'), null)
}

// ---- a refusal is not retried --------------------------------------------------------------------------------------
export async function test_a_refused_poll_is_not_retried() {
  openSmall()
  scaleTimers(0)
  const H = await import('../src/tools/transfer-api')
  let polls = 0
  mockFetch((r): Reply => {
    if (r.method === 'POST' && r.path.endsWith('/hosting/jobs')) return { body: hostRunning }
    if (current(r, '/hosting/jobs/current')) { polls++; return { status: 404, body: { detail: 'no hosting job' } } }
    return { body: {} }
  })
  await H.runHosting()
  await settle()
  assert.equal(polls, 1, 'a 404 (the job is gone) is final: no retry')
  assert.equal(H.hosting.value, null)
}
