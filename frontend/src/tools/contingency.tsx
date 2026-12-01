import { useEffect, useState } from 'preact/hooks'
import { api, type CtgItem, type CtgSets } from '../api'
import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { flyToBranches, flyToSub, override, unrated } from '../map/map'
import { Icon } from '../ui/icons'
import { Bar, EmptyState, Section, Seg, Stat } from '../ui/widgets'
import { NOT_RUN, registerTool } from './registry'

// The outage a row shows: ranks move while AC results stream in, so a reply is matched by this, not by row.
const outageKey = (it: CtgItem) => `${it.branch}|${it.label}`
let postSeq = 0

export async function selectContingency(i: number | null) {
  const seq = ++postSeq
  S.ctgSelected.value = i
  const c = S.ctg.value
  const net = S.network.value
  if (i === null || !c || !net) { override.value = null; return }
  const it = c.items[i]
  const list = overloadsOf(it).list
  const opened = opens(it)
  const tp = S.topo.value
  if (opened.length || list.length) flyToBranches([...opened, ...list.map((o) => o.branch)])
  else if (it.gens?.length && tp) flyToSub(tp.busSub[net.gens.bus[it.gens[0]]])
  // Post-contingency flows for the whole map: exact for the DC model, radial outages included. The endpoint
  // takes one branch, so a list contingency that opens several (or trips units) keeps the base flows.
  if (opened.length !== 1 || it.gens?.length) { override.value = null; return }
  try {
    const po = await api.postOutage(net.session, it.branch)
    const now = S.ctgSelected.value
    const shown = now === null ? undefined : S.ctg.value?.items[now]
    if (seq !== postSeq || S.network.value?.session !== net.session || !shown || outageKey(shown) !== outageKey(it)) return
    override.value = { p: po.p, loading: po.loading, label: `after outage of ${it.label}` }
  } catch {
    if (seq === postSeq) override.value = null
  }
}

// The branches a contingency opens (an imported list contingency may open several, or none and trip units).
const opens = (it: CtgItem) => (it.branches ?? [it.branch]).filter((k) => k >= 0)

/** The overloads an outage's row, detail and map show: AC's once AC solved it (none, if AC found none, whatever the DC
 * screen flagged), else the DC screen's, with `dc` set so they are labelled as such. */
function overloadsOf(it: CtgItem): { list: { branch: number; label: string; loading: number; base?: number | null; added?: boolean }[]; dc: boolean } {
  return it.ac?.converged ? { list: it.ac.overloads ?? [], dc: false } : { list: it.dc.overloads, dc: true }
}

/** Whether an outage's violations are all the base case's (none it adds or makes materially worse). */
function baseOnly(it: CtgItem): boolean {
  const r = it.ac ? (it.ac.converged ? it.ac : null) : it.dc
  return r != null && r.new === 0 && (r.worsened ?? 0) === 0
}

function worst(it: any) {
  return it.ac && it.ac.max_loading != null ? it.ac.max_loading : it.dc.max_loading
}

type Method = 'all' | '25' | '0'

// A run-time estimate: the server rounds to 0.1 s, so a small case's reads 0.0
const about = (s: number) => (s < 0.05 ? 'under 0.1 s' : `about ${F.duration(s)}`)

function CtgPanel() {
  const c = S.ctg.value
  const net = S.network.value
  const prog = S.ctgProgress.value
  const est = S.ctgEstimate.value
  const job = c?.job
  const running = !!job && ['pending', 'screening', 'running'].includes(job.state)
  const lost = S.ctgLost.value // the poll gave up on a job the server may still be running
  // Full AC is the default on every case: the background job makes it practical even at 15k branches.
  const [k, setK] = useState<Method>('all')
  const sel = S.ctgSelected.value
  useEffect(() => { void A.loadCtgEstimate() }, [net?.session, S.wstate.value?.version])
  // an uploaded model may bring its own contingency list (.con) and monitored set (.mon)
  const [sets, setSets] = useState<CtgSets | null>(null)
  const [src, setSrc] = useState<'n1' | 'imported' | null>(null) // null: the list when there is one
  const [monitored, setMonitored] = useState(true)
  useEffect(() => {
    let live = true
    setSets(null)
    if (net && net.imported) api.ctgSets(net.session).then((x) => live && setSets(x)).catch(() => {})
    return () => { live = false }
  }, [net?.session, S.wstate.value?.version])
  const source = sets?.imported ? (src ?? 'imported') : 'n1'
  const list = source === 'imported' ? sets!.imported! : null
  const ran = job?.source === 'imported' ? 'imported' : 'n1'
  // the lab's measured share of AC-violating outages that the DC top-25 shortlist misses (Texas2k)
  const sl = S.approximations.value.find((a) => a.id === 'n1_ac_shortlist')
  const missed = sl?.error != null ? `${Math.round(sl.error * 100)}%` : '83%'
  // the case the lab row was measured on, by its title: a case this build does not list goes unnamed
  const labTitle = !sl?.case || sl.case === 'texas2k' ? 'Texas2k' : S.cases.value.find((x) => x.id === sl.case)?.title
  const labOn = labTitle ? `on ${labTitle} the lab measured it` : 'measured on another case, the lab found it'
  const nOut = list ? list.count : est?.outages ?? c?.screened
  // the estimate is for N-1 over every branch: scale it to the list
  const fullS = est?.full_s != null && list && est.outages ? (est.full_s * list.count) / est.outages : est?.full_s
  const noRatings = unrated() // no branch loading is defined: rows show none
  return (
    <div class="panel-body">
      <Section title={sets?.imported ? 'Contingency analysis' : 'N-1 analysis'}>
        {list
          ? <p class="hint">Each contingency in the imported list opens its branches and trips its units together: an instant DC
              screen, then full AC Newton-Raphson on every contingency across the worker pool, worst first. Results stream into
              the ranking as they land.</p>
          : <p class="hint">Every in-service branch is outaged in turn: an instant DC screen through LODF, then full AC
              Newton-Raphson on every outage across the worker pool, worst DC outages first. Results stream into the
              ranking as they land; the studio stays usable while it runs.</p>}
        {sets?.imported && (
          <div class="ctg-src">
            <Seg small label="Contingencies" value={source} onChange={setSrc} options={[
              { id: 'n1', label: `N-1 · every branch (${F.count(sets.n1)})`, title: 'Outage every in-service branch in turn' },
              { id: 'imported', label: `Imported list · ${sets.imported.source ?? 'upload'} (${F.count(sets.imported.count)})`, title: 'The contingencies defined in the uploaded .con file' }]} />
          </div>
        )}
        {sets?.monitor && (
          <label class="check">
            <input type="checkbox" checked={monitored} onChange={(e) => setMonitored((e.target as HTMLInputElement).checked)} />
            <span>Monitored set · {sets.monitor.source ?? 'upload'} ({F.count(sets.monitor.branches)} branches, {F.count(sets.monitor.interfaces)} interface{sets.monitor.interfaces === 1 ? '' : 's'})
              <small class="muted">{monitored ? 'Violations are counted on the monitored elements only.' : 'Every branch and bus is checked.'}</small></span>
          </label>
        )}
        <div class="row">
          <span class="row-l">Method</span>
          <Seg small value={k} onChange={setK} options={[
            { id: 'all', label: 'Full AC', title: 'AC-solve every outage across the worker pool: exact, the default' },
            { id: '25', label: 'Top 25', title: 'Fast screen: AC-check only the 25 worst DC outages. The lab measured it missing most AC violations' },
            { id: '0', label: 'DC only', title: 'LODF screen only (well under a second); blind to voltage and reactive limits' }]} />
        </div>
        {k === 'all' && est && (
          <p class="muted small ctg-est">
            {list ? `${F.count(list.count)} contingencies` : `${F.mw(est.outages)} outages`}{fullS != null
              ? <> · {about(fullS)} on {est.workers} worker{est.workers === 1 ? '' : 's'} ({F.ms(est.ms_per_outage)} per outage solve)</>
              : est.ac ? null : <> · the base case has no AC solution, so the sweep is DC only</>}
          </p>
        )}
        {k === '25' && (
          <div class="ctg-note" role="note">
            <b>Fast screen.</b> Top 25 AC-checks just the 25 worst outages from the DC screen. It can miss
            voltage-collapse outages: {labOn} missing {missed} of the outages that violate limits in AC. <b>Full AC</b> is exact
            {fullS != null ? ` (${about(fullS)} here)` : ''}.
            <button class="link" onClick={() => setK('all')}>Use Full AC</button>
          </div>
        )}
        {k === '0' && <div class="ctg-note" role="note"><b>DC only.</b> Flows from the LODF screen; voltages and reactive limits are not checked.</div>}
        <div class="row ctg-job" data-state={job?.state ?? 'idle'}>
          {!running && c && (
            <button class="btn primary" disabled={!net} onClick={() => A.runContingency(k === 'all' ? 1000000 : Number(k), { source, monitored })}>
              <Icon.play size={14} /> {list ? 'Run the list' : 'Run N-1'}
            </button>
          )}
          {running && lost && (
            <div class="banner warn" role="alert">{lost}{' '}
              <button class="btn sm" onClick={() => A.resumeContingency()}>Resume</button>{' '}
              <button class="btn sm" onClick={() => A.cancelContingency()}>Cancel</button>
            </div>
          )}
          {running && prog && !lost && (
            <>
              <span class="progress ctg-progress" role="status" aria-live="polite">
                <Bar value={prog.done} max={prog.total} />
                {job?.state === 'running'
                  ? <>AC {F.mw(prog.done)} / {F.mw(prog.total)}{job.eta_s != null ? ` · ${F.duration(job.eta_s)} left` : ' · timing…'}</>
                  : <>DC screen of {F.mw(c?.screened)} outages…</>}
              </span>
              <button class="btn" onClick={() => A.cancelContingency()}>Cancel</button>
            </>
          )}
        </div>
        {job?.state === 'cancelled' && (
          <div class="ctg-note" role="note">
            <b>Cancelled</b> after {F.mw(job.done)} of {F.mw(job.total)} AC solves ({F.duration(job.elapsed_s)}). The worst DC
            outages were solved first; the rest keep their DC screen result and are marked <b>DC</b>. Run again for the
            complete answer.
          </div>
        )}
      </Section>
      {c && net && (
        <>
          <div class="stats">
            <Stat label={ran === 'imported' ? 'Contingencies screened' : 'Outages screened'} value={F.mw(c.screened)} />
            <Stat label={running ? 'With violations so far' : 'With violations'} value={F.mw(c.with_violations)} tone={c.with_violations ? 'warn' : 'ok'} />
            {(c.base_violations ?? 0) > 0 && <Stat label="Base-case violations" value={F.mw(c.base_violations)} tone="warn" />}
            {c.diverged !== undefined && c.ac_confirmed > 0 && <Stat label="AC unsolvable" value={F.mw(c.diverged)} tone={c.diverged ? 'hot' : 'ok'} />}
            {c.voltage_violations !== undefined && c.ac_confirmed > 0 && <Stat label="Voltage violations" value={F.mw(c.voltage_violations)} tone={c.voltage_violations ? 'warn' : 'ok'} />}
            <Stat label="DC screen" value={F.ms(c.timings.dc_ms)} />
            <Stat label={`AC × ${F.mw(c.ac_confirmed)}`} value={F.ms(c.timings.ac_ms)} />
          </div>
          {(c.base_violations ?? 0) > 0 && (
            <p class="muted small ctg-base">The base case already has {F.mw(c.base_violations)} violation{c.base_violations === 1 ? '' : 's'},
              and they are not counted: {F.mw(c.with_violations)} outages add a violation or make one materially worse
              {c.with_any_violations != null && c.with_any_violations > c.with_violations
                ? <>; {F.mw(c.with_any_violations - c.with_violations)} more only repeat the base case's (rows marked <b>base only</b>)</>
                : null}.</p>
          )}
          {job?.source === 'imported' && <p class="muted small ctg-base">Imported list{job.monitored ? ', monitored set applied' : ', every element checked'}.</p>}
          {noRatings && <p class="muted small ctg-base">This case has no branch ratings, so loading is not defined: outages rank by
            voltage violations and the load they cut off.</p>}
          <Section title={`${ran === 'imported' ? 'Ranked contingencies' : 'Ranked outages'}${running && !lost ? ' (updating)' : ''}`} aside={sel !== null ? <button class="link" onClick={() => selectContingency(null)}>Clear</button> : null}>
            <ol class="ctg-list">
              {c.items.map((it, i) => {
                const w = worst(it)
                const over = overloadsOf(it)
                const nOver = over.list.length
                const nV = it.ac?.voltage?.length ?? 0
                const nItf = it.ac?.interfaces?.length ?? 0
                const nEl = it.elements?.length ?? 0
                const left = it.not_simulated ?? []
                const diverged = it.ac && !it.ac.converged
                const pending = !it.ac && running && job?.mode !== 'dc'
                return (
                  <li class={`ctg ${sel === i ? 'on' : ''}`} key={`${it.branch}|${it.label}`}>
                    <button class="ctg-main" onClick={() => selectContingency(sel === i ? null : i)}>
                      <span class="ctg-rank">{it.rank}</span>
                      <span class="ctg-body">
                        <span class="item-t">{it.label}</span>
                        <span class="item-s">
                          {it.elements ? `${nEl} element${nEl === 1 ? '' : 's'}` : it.kv != null ? F.kv(it.kv) : ''}
                          {left.length ? ' · partly simulated' : ''}
                          {it.radial ? (it.islanded ? ` · islands ${it.islanded} bus${it.islanded > 1 ? 'es' : ''}` : ' · splits the network') : ''}
                          {it.lost_mw > 0 ? ` · cuts off ${F.mw1(it.lost_mw)} MW of load` : ''}{(it.lost_gen_mw ?? 0) > 0 ? ` · ${F.mw1(it.lost_gen_mw)} MW of generation` : ''}
                          {it.ac ? (diverged ? ' · AC unsolvable' : ' · AC') : pending ? ' · DC, AC pending' : ' · DC'}
                          {nOver ? ` · ${nOver}${diverged ? ' DC' : ''} overload${nOver > 1 ? 's' : ''}` : ''}{nItf ? ` · ${nItf} interface${nItf > 1 ? 's' : ''}` : ''}{nV ? ` · ${nV} voltage` : ''}
                          {baseOnly(it) && (nOver || nV || nItf) ? ' · base only' : ''}
                        </span>
                      </span>
                      <span class={`ctg-load ${diverged ? 'hot' : w > 100 ? 'warn' : ''} ${pending ? 'pending' : ''}`}>{diverged ? '✕' : F.pct(noRatings ? null : w)}</span>
                    </button>
                    {sel === i && (
                      <div class="ctg-detail">
                        {diverged && <p class="hint warn">Newton-Raphson did not converge after this outage: a likely voltage-collapse case.</p>}
                        {left.length > 0 && (
                          <div class="hint warn">Not simulated: these results leave out
                            <ul aria-label="Actions not simulated">{left.map((a) => <li><code>{a}</code></li>)}</ul>
                          </div>
                        )}
                        {it.elements && (
                          <ul class="ctg-elems" aria-label="Elements">{it.elements.map((e, j) => {
                            const k = it.branches?.[j]
                            return <li>{k != null && j < (it.branches?.length ?? 0)
                              ? <button class="link" onClick={() => { S.selection.value = { kind: 'branch', id: k }; flyToBranches([k]) }}>{e}</button>
                              : e}</li>
                          })}</ul>
                        )}
                        {it.ac?.interfaces?.map((f) => (
                          <div class="kv-row" title={`${F.mw1(f.mw)} MW${f.missing?.length ? `\nNot in the case, so not summed: ${f.missing.join('; ')}` : ''}`}>
                            <span>Interface {f.name}{f.missing?.length ? ` (partial: ${f.missing.length} member${f.missing.length > 1 ? 's' : ''} missing)` : ''}</span>
                            <b class={f.loading > 100 ? 'warn' : ''}>{F.pct(f.loading)}</b></div>
                        ))}
                        {over.dc && over.list.length > 0 && <p class="muted small">DC screen{diverged ? ' (AC did not converge)' : ''}:</p>}
                        {!over.dc && !over.list.length && <p class="muted small">No branch overloads in AC.</p>}
                        {over.list.map((o) => (
                          <button class="kv-row" onClick={() => { S.selection.value = { kind: 'branch', id: o.branch } }}>
                            <span>{o.label}{o.added === false ? <small class="muted"> base {F.pct(o.base)}</small> : ''}</span>
                            <b class={o.loading > 100 && o.added !== false ? 'warn' : ''}>{F.pct(o.loading)}</b>
                          </button>
                        ))}
                        {it.ac?.voltage?.map((v) => (
                          <div class="kv-row"><span>{v.name}{v.added === false && v.base != null ? <small class="muted"> base {F.pu(v.base)} pu</small> : ''}</span>
                            <b class={v.added === false ? '' : 'warn'}>{F.pu(v.vm)} pu</b></div>
                        ))}
                        {it.ac && it.ac.converged && <p class="muted small">AC: {it.ac.iterations} iterations, {F.ms(it.ac.ms)} · min V {F.pu(it.ac.vmin)} pu</p>}
                        <p class="muted small">{opens(it).length === 1 && !it.gens?.length
                          ? 'Map shows post-outage loading (DC sensitivities on the current flows).'
                          : 'Map highlights what this contingency opens; post-outage flows are drawn for single-branch outages only.'}</p>
                      </div>
                    )}
                  </li>
                )
              })}
            </ol>
          </Section>
        </>
      )}
      {!c && (
        <EmptyState action={{ label: <><Icon.play size={14} /> {list ? 'Run the list' : 'Run N-1'}</>, disabled: !net,
          onClick: () => A.runContingency(k === 'all' ? 1000000 : Number(k), { source, monitored }) }}>
          {list
            ? `No ranking yet: run the list to rank its ${F.count(list.count)} contingencies by the violations they cause.`
            : `No ranking yet: run N-1 to rank ${nOut ? `all ${F.mw(nOut)} outages` : 'every outage'} by the violations they cause.`}</EmptyState>
      )}
    </div>
  )
}

registerTool({
  id: 'contingency', title: 'Contingency', key: 'c', order: 40, icon: Icon.contingency, Panel: CtgPanel, needs: 'physical cases',
  status: () => {
    const c = S.ctg.value
    const j = c?.job
    const p = S.ctgProgress.value
    if (j && S.ctgLost.value) return { label: 'lost contact', tone: 'warn' }
    if (j && ['pending', 'screening', 'running'].includes(j.state)) return { label: p?.total ? `running ${Math.round((100 * p.done) / p.total)}%` : 'screening', tone: 'busy' }
    if (!c) return NOT_RUN
    if (j?.state === 'failed') return { label: 'failed', tone: 'hot' }
    const n = c.with_violations
    const label = `${F.count(n)} with violations`
    return { label: j?.state === 'cancelled' ? `cancelled · ${label}` : label, tone: n ? 'warn' : 'ok' }
  },
})
