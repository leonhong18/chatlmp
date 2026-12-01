import * as F from '../format'
import * as S from '../store'
import { fitPoints, flyToBranches, unrated } from '../map/map'
import { Icon } from '../ui/icons'
import { Bar, EmptyState, Section, Seg, Stat } from '../ui/widgets'
import { NOT_RUN, registerTool } from './registry'
import * as H from './transfer-api'

// Frame a picked site with the element that limits it and the outage that sets the limit.
async function pick(i: number) {
  const d = await H.pickSite(i)
  const net = S.network.value
  const h = H.hosting.value
  if (!d || !net || !h) return
  const b = h.payload.buses[i]
  const pts = [{ lon: net.buses.lon[b], lat: net.buses.lat[b] }]
  for (const k of [...(d.branch != null ? [d.branch] : []), ...(d.ctg_branches ?? [])])
    for (const e of [net.branches.f[k], net.branches.t[k]]) pts.push({ lon: net.buses.lon[e], lat: net.buses.lat[e] })
  fitPoints(pts, 9)
}

// The hosting heatmap: how much generation (injection) or load (withdrawal) every candidate bus can take before any
// monitored element exceeds its limit in the base case or after any contingency (the solver's engine/hosting.py).

/** A voltage-class pick: buttons for a few classes, a menu for more (a case with many classes would overflow the panel). */
export function LevelPick(props: { label: string; value: string; options: { id: string; label: string; title?: string }[]; onChange: (v: string) => void }) {
  if (props.options.length <= 4) return <Seg small label={props.label} value={props.value} onChange={props.onChange} options={props.options} />
  return (
    <select aria-label={props.label} value={props.value} style={{ width: 'auto' }} onChange={(e) => props.onChange((e.target as HTMLSelectElement).value)}>
      {props.options.map((o) => <option value={o.id} title={o.title}>{o.label}</option>)}
    </select>
  )
}

function Options() {
  const net = S.network.value
  const o = H.hostingOptions.value
  const set = (patch: Partial<typeof o>) => (H.hostingOptions.value = { ...o, ...patch })
  const levels = [...new Set(net?.buses.kv ?? [])].filter((v) => v >= 60).sort((a, b) => a - b)
  const candOpts = levels.map((v) => ({ id: String(v), label: `≥ ${F.kv(v)}`, title: `Candidate sites: every bus at ${F.kv(v)} and above` }))
  const monOpts = [{ id: '0', label: 'All', title: 'Every rated branch in service' },
    ...levels.slice(1).map((v) => ({ id: String(v), label: `≥ ${F.kv(v)}`, title: `Only branches at ${F.kv(v)} and above` }))]
  const candVal = String(levels.find((v) => v >= o.min_kv - 1e-6) ?? levels[levels.length - 1] ?? 0)
  return (
    <>
      {candOpts.length > 1 && (
        <div class="row">
          <span class="row-l">Sites</span>
          <LevelPick label="Candidate voltage" value={candVal} onChange={(v) => set({ min_kv: Number(v) })} options={candOpts} />
        </div>
      )}
      {monOpts.length > 1 && (
        <div class="row">
          <span class="row-l">Monitored</span>
          <LevelPick label="Monitored voltage" value={String(o.monitor_min_kv)} onChange={(v) => set({ monitor_min_kv: Number(v) })} options={monOpts} />
        </div>
      )}
      <div class="row">
        <span class="row-l">Contingencies</span>
        <Seg small label="Contingency set" value={o.contingencies} onChange={(v) => set({ contingencies: v })} options={[
          { id: 'n1', label: 'N-1', title: 'Every in-service branch (outages that island buses are skipped and counted)' },
          ...(net?.imported ? [{ id: 'imported' as const, label: 'Imported list', title: "The model's own contingency list (.con)" }] : []),
          { id: 'none', label: 'None', title: 'Base case only' }]} />
      </div>
      <div class="row">
        <span class="row-l">Balanced by</span>
        <Seg small label="Balancing group" value={o.balance} onChange={(v) => set({ balance: v })} options={[
          { id: 'gen', label: 'Units', title: 'An injection displaces online units in proportion to capacity; a new load is served by them' },
          { id: 'load', label: 'Loads', title: 'An injection serves the system load in proportion to MW; a new load displaces it' }]} />
      </div>
    </>
  )
}

function SiteCard({ d }: { d: H.SiteDetail }) {
  const side = d.side
  return (
    <Section title={`${d.name} · ${F.kv(d.kv)}`} aside={<button class="link" onClick={() => H.pickSite(null)}>Clear</button>}>
      <div class="callout">
        <span class="callout-v">{d.capped ? `≥ ${F.count(d.mw)}` : F.count(d.mw)} MW</span>
        <span class="callout-l">{side === 'gen' ? 'of new generation' : 'of new load'} before any {H.hosting.value && !H.withOutages(H.hosting.value.payload) ? 'base-case' : 'N-1'} violation
          {d.ac && <> · <span class={`chip ${d.ac.status === 'converged' ? '' : 'warn'}`} title={`${d.ac.solves} AC solves on the limiting contingency`}>
            {H.acText(d.ac)}</span></>}</span>
      </div>
      {d.element ? (
        <dl class="kv site-lim">
          <dt>Limited by</dt>
          <dd><button class="link" onClick={() => d.branch != null && flyToBranches([d.branch, ...(d.ctg_branches ?? [])])}>{d.element}</button></dd>
          <dt>After</dt><dd>{d.contingency_id != null && d.contingency_id < 0 ? 'base case (no contingency)' : d.contingency}</dd>
          <dt>Distribution factor</dt><dd>{F.signedPct((d.tdf ?? 0) * 100, 1)} of each MW</dd>
          <dt>Flow before / limit</dt><dd>{F.mw(d.p0 != null ? Math.abs(d.p0) : null)} / {F.mw(d.limit)} MW · headroom {F.mw(d.headroom)} MW</dd>
        </dl>
      ) : <p class="muted small">Nothing limits this site below the study cap ({F.count(H.hosting.value?.payload.max_mw)} MW).</p>}
      {S.override.value && <p class="hint" aria-live="polite">Map: {S.override.value.label}. The limiter is marked in the overload colour, the outage in the highlight colour.</p>}
    </Section>
  )
}

function HostingPanel() {
  const net = S.network.value
  const h = H.hosting.value
  const job = H.hostingJob.value
  const side = H.hostingSide.value
  const lost = H.hostingLost.value // the poll gave up on a job the server may still be running
  const running = job?.state === 'running' && !lost
  const shown = h && H.current(h) ? h.payload : null
  const sd = shown?.[side]
  const d = H.site.value
  if (!net) return null
  const skipped = shown ? Object.entries(shown.counts.skipped).map(([k, n]) => `${F.count(n)} ${k}`).join(', ') : ''
  const best = sd?.top.length ? Math.max(...sd.top.map((t) => t.mw)) : null // no limited site: no best one
  // Nothing monitored (no ratings, or none at the Monitored voltage): every site sits at the study cap, so the stats say nothing.
  const kvMon = shown?.options?.monitor_min_kv ?? 0
  const noLimit = shown && !shown.counts.monitored
    ? `${unrated() ? 'This case has no branch ratings' : `No rated branch${kvMon > 0 ? ` at ${F.kv(kvMon)} or above` : ''} is in service`}: nothing limits hosting, so every site shows the ${F.count(shown.max_mw)} MW study cap.`
    : null
  return (
    <div class="panel-body">
      <Section title="Hosting capacity">
        <p class="hint">The most generation or load each bus can take before any line or transformer exceeds its rating,
          in the base case or after any single outage. Shift factors are solved from this network on every run.</p>
        <div class="row">
          <span class="row-l">Show</span>
          <Seg small label="Hosting side" value={side} onChange={(v) => { H.hostingSide.value = v; if (d) H.pickSite(null) }} options={[
            { id: 'gen', label: 'Generation', title: 'Injection capability: MW of new generation at the bus' },
            { id: 'load', label: 'Load', title: 'Load hosting: MW of new load at the bus (e.g. a data centre)' }]} />
        </div>
        <Options />
        {lost && <div class="banner warn" role="alert">{lost}{' '}
          <button class="btn sm" onClick={() => H.resumeHosting()}>Resume</button>{' '}
          <button class="btn sm" onClick={() => H.cancelHosting()}>Cancel</button></div>}
        {(running || shown) && !lost && <div class="row">
          {running
            ? <>
                <span class="muted" role="status">{job!.total ? `Screening ${F.count(job!.done)} of ${F.count(job!.total)} elements` : 'Building the screen…'}
                  {' '}· {F.duration(job!.elapsed_s)}</span>
                <button class="btn sm" onClick={() => H.cancelHosting()}>Cancel</button>
              </>
            : <>
                <button class="btn primary" onClick={() => H.runHosting()}><Icon.play size={14} /> Run hosting</button>
                {shown && <span class="muted">{F.count(shown.counts.candidates)} sites · {F.ms(shown.timings.total_ms)}</span>}
              </>}
        </div>}
        {h && !H.current(h) && !running && <p class="muted small" role="note">The network changed since the last run: run it again.</p>}
      </Section>
      {shown && sd && (
        <>
          {noLimit
            ? <p class="banner" role="note">{noLimit}</p>
            : <div class="stats">
                <Stat label="Median site" value={F.count(sd.median)} unit="MW" />
                <Stat label="Best site" value={F.count(best)} unit={best == null ? undefined : 'MW'} />
                <Stat label={`≥ ${F.count(shown.max_mw)} MW`} value={F.count(sd.capped_count)} />
                <Stat label="Contingencies" value={F.count(shown.counts.contingencies)} />
              </div>}
          {d && d.side === side ? <SiteCard d={d} /> : !noLimit && <p class="hint">Click a substation on the map{sd.top.length ? ', or a site below,' : ''} for its limiter.</p>}
          {sd.top.length > 0 && <Section title={side === 'gen' ? 'Best sites for generation' : 'Best sites for load'}>
            <ul class="ctg-list" aria-label="Best sites">
              {sd.top.map((t) => (
                <li class={`ctg ${d?.index === t.index && d.side === side ? 'on' : ''}`} key={t.index}>
                  <button class="ctg-main" onClick={() => pick(t.index)}>
                    <span class="ctg-body">
                      <span class="item-t">{t.name}</span>
                      <span class="item-s">{F.kv(t.kv)} · {t.element ? `${t.element}${t.contingency_id != null && t.contingency_id >= 0 ? ` after ${t.contingency}` : ' (base case)'}` : 'no limit up to the cap'}
                        {t.ac && <> · <span class={`chip ${t.ac.status === 'converged' ? '' : 'warn'}`}>{H.acText(t.ac)}</span></>}</span>
                    </span>
                    <span class="num">{t.capped ? '≥ ' : ''}{F.count(t.mw)}</span>
                    <Bar value={t.mw} max={best ?? 1} />
                  </button>
                </li>
              ))}
            </ul>
          </Section>}
          <p class="muted small scopf-foot">{F.count(shown.counts.candidates)} sites × {F.count(shown.counts.monitored)} monitored × {F.count(shown.counts.contingencies)} contingencies
            {skipped ? ` (${skipped} skipped)` : ''} · {F.count(shown.counts.pre_existing)} (element, contingency) pairs already over their limit skipped · DC screen, AC check of the best {F.count(sd.ac.length)}
            {' '}· min TDF {F.pct(shown && H.hostingOptions.value.min_tdf * 100, 0)}</p>
        </>
      )}
      {!shown && !running && !lost && (
        <EmptyState action={{ label: <><Icon.play size={14} /> Run hosting</>, onClick: () => H.runHosting() }}>
          No screen on this network yet: one run maps every bus's {side === 'gen' ? 'injection capability' : 'load hosting'} and what limits it.</EmptyState>
      )}
    </div>
  )
}

registerTool({
  id: 'hosting', title: 'Hosting', key: 'x', order: 35, icon: Icon.hosting, Panel: HostingPanel, needs: 'physical cases',
  status: () => {
    const j = H.hostingJob.value
    const h = H.hosting.value
    if (j?.state === 'running' && H.hostingLost.value) return { label: 'lost contact', tone: 'warn' }
    if (j?.state === 'running') return { label: j.total ? `running ${Math.round((100 * j.done) / j.total)}%` : 'running', tone: 'busy' }
    if (h && H.current(h)) return { label: `${F.count(h.payload.counts.candidates)} sites`, tone: 'ok' }
    return h ? { label: 'out of date', tone: 'warn' } : NOT_RUN
  },
  onActivate: () => {
    const h = H.hosting.value
    if (h && H.current(h)) S.contour.value = 'hosting'
    else if (H.hostingJob.value?.state !== 'running') H.runHosting()
  },
  onMapClick: (kind, id) => {
    const h = H.hosting.value
    const tp = S.topo.value
    if (kind !== 'sub' || !h || !H.current(h) || !tp) return false
    // the station's best candidate bus on the side shown
    const side = H.hostingSide.value
    let best = -1
    for (const b of tp.subs[id].buses) {
      const i = h.payload.buses.indexOf(b)
      if (i >= 0 && (best < 0 || h.payload[side].mw[i] > h.payload[side].mw[best])) best = i
    }
    if (best < 0) return false
    pick(best)
    return false // the substation is selected too (inspector)
  },
})
