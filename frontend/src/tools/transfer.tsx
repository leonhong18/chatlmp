import { useState } from 'preact/hooks'
import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { flyToBranches } from '../map/map'
import { Icon } from '../ui/icons'
import { Bar, EmptyState, Section, Seg } from '../ui/widgets'
import { LevelPick } from './hosting'
import { NOT_RUN, registerTool } from './registry'
import * as H from './transfer-api'

type End = 'source' | 'sink'

function EndPicker(props: { which: End }) {
  const net = S.network.value
  const ends = S.transferEnds.value
  const cur = ends[props.which]
  // the mode the user picked, kept while the end is still empty (choosing Bus clears the end until a bus is clicked)
  const [mode, setMode] = useState<'area' | 'bus' | null>(null)
  if (!net) return null
  const areas = Object.entries(net.areas)
  const kind = cur?.kind === 'bus' || cur?.kind === 'area' ? cur.kind : mode ?? (areas.length > 1 ? 'area' : 'bus')
  const name = props.which === 'source' ? 'Source' : 'Sink'
  const set = (v: { kind: string; id: number; label: string } | null) => { A.setTransferEnds({ [props.which]: v }) }
  const picking = S.pickTarget.value === props.which
  return (
    <div class={`end end-${props.which}`}>
      <div class="end-h">
        <span class="end-dot" />
        <b>{props.which === 'source' ? 'Source' : 'Sink'}</b>
        <Seg small value={kind} onChange={(k) => {
          setMode(k as 'area' | 'bus')
          if (k === 'area') { const [id, label] = areas[0]; set({ kind: 'area', id: Number(id), label }) } else set(null)
        }} options={[{ id: 'area', label: 'Area', disabled: areas.length < 2 }, { id: 'bus', label: 'Bus' }]} />
      </div>
      {kind === 'area' ? (
        <select aria-label={`${name} area`} value={cur?.kind === 'area' ? String(cur.id) : ''} onChange={(e) => {
          const id = (e.target as HTMLSelectElement).value
          set({ kind: 'area', id: Number(id), label: net.areas[id] })
        }}>
          {areas.map(([id, name]) => <option value={id}>{name}</option>)}
        </select>
      ) : (
        <button class={`btn pick ${picking ? 'active' : ''}`} onClick={() => (S.pickTarget.value = picking ? null : props.which)}>
          <Icon.target size={14} /> {cur ? cur.label : picking ? 'Click a substation…' : 'Pick on map'}
        </button>
      )}
    </div>
  )
}

// Transfer capability with contingencies: FCITC per direction, the limiter table, AC checks (the solver's
// engine/transfer.py)
function FcitcSection() {
  const net = S.network.value
  const { source, sink } = S.transferEnds.value
  const o = H.atcOptions.value
  const set = (patch: Partial<typeof o>) => (H.atcOptions.value = { ...o, ...patch })
  const a = H.atc.value
  const job = H.atcJob.value
  const lost = H.atcLost.value // the poll gave up on a job the server may still be running
  const running = job?.state === 'running' && !lost
  const otherEnds = !!a && !H.forEnds(a, { source, sink }) // run for another source or sink than the ones shown
  const shown = a && H.current(a) && !otherEnds ? a.payload : null
  const pick = H.atcPick.value
  if (!net) return null
  const levels = [...new Set(net.buses.kv)].filter((v) => v >= 60).sort((x, y) => x - y)
  const monOpts = [{ id: '0', label: 'All', title: 'Every rated branch in service' },
    ...levels.slice(1).map((v) => ({ id: String(v), label: `≥ ${F.kv(v)}`, title: `Only branches at ${F.kv(v)} and above` }))]
  const run = () => {
    if (!source || !sink) return
    const ep = (e: { kind: string; id: number }) => ({ kind: e.kind, id: e.id }) as import('../api').Endpoint
    const dirs = [{ source: ep(source), sink: ep(sink) }]
    if (o.both) dirs.push({ source: ep(sink), sink: ep(source) })
    H.runAtc(dirs)
  }
  return (
    <Section title="Transfer capability with contingencies">
      <p class="hint">FCITC: the largest transfer before any monitored element exceeds its limit in the base case or after
        any outage (elements moved less than {F.pct(o.min_tdf * 100, 0)} per MW are not counted). The most limiting pairs are re-solved in AC.</p>
      {monOpts.length > 1 && (
        <div class="row">
          <span class="row-l">Monitored</span>
          <LevelPick label="Monitored voltage" value={String(o.monitor_min_kv)} onChange={(v) => set({ monitor_min_kv: Number(v) })} options={monOpts} />
        </div>
      )}
      <div class="row">
        <span class="row-l">Contingencies</span>
        <Seg small label="Contingency set" value={o.contingencies} onChange={(v) => set({ contingencies: v })} options={[
          { id: 'n1', label: 'N-1', title: 'Every in-service branch (islanding outages skipped and counted)' },
          ...(net.imported ? [{ id: 'imported' as const, label: 'Imported list', title: "The model's own contingency list (.con)" }] : []),
          { id: 'none', label: 'None', title: 'Base case only' }]} />
      </div>
      <div class="row">
        <span class="row-l">Directions</span>
        <Seg small label="Directions" value={o.both ? 'both' : 'one'} onChange={(v) => set({ both: v === 'both' })} options={[
          { id: 'one', label: 'Source → sink' }, { id: 'both', label: 'Both ways', title: 'Also the reverse transfer, in the same scan' }]} />
      </div>
      <div class="row">
        {lost
          ? <div class="banner warn" role="alert">{lost}{' '}
              <button class="btn sm" onClick={() => H.resumeAtc()}>Resume</button>{' '}
              <button class="btn sm" onClick={() => H.cancelAtc()}>Cancel</button></div>
          : running
          ? <><span class="muted" role="status">{job!.total ? `Screening ${F.count(job!.done)} of ${F.count(job!.total)} contingencies` : 'Building the screen…'}</span>
              <button class="btn sm" onClick={() => H.cancelAtc()}>Cancel</button></>
          : <><button class="btn primary" disabled={!source || !sink} onClick={run}><Icon.play size={14} /> Compute FCITC</button>
              {shown && <span class="muted">{F.count(shown.counts.monitored)} monitored × {F.count(shown.counts.contingencies)} contingencies</span>}</>}
      </div>
      {a && !H.current(a) && !running && <p class="muted small" role="note">The network changed since the last run: compute it again.</p>}
      {a && H.current(a) && otherEnds && !running && <p class="muted small" role="note">The source or sink changed since the last run ({a.payload.directions[0]?.label}):
        compute it again.</p>}
      {shown && shown.directions.map((d) => {
        const top = d.limiters[0]
        const maxMw = Math.max(1, ...d.limiters.slice(0, 10).map((r) => r.mw ?? 0))
        return (
          <div class="fcitc-dir" key={d.index}>
            <div class="callout">
              <span class="callout-v">{d.fcitc != null ? `${F.mw(d.fcitc)} MW` : 'unlimited'}</span>
              <span class="callout-l">{d.label}{top?.ac && <> · <span class={`chip ${top.ac.status === 'converged' ? '' : 'warn'}`}
                title={`AC re-solve of the binding pair (${top.ac.solves} solves)`}>{H.acText(top.ac)}</span></>}</span>
            </div>
            <ul class="ctg-list" aria-label={`Limiters ${d.label}`}>
              {d.limiters.slice(0, 10).map((r) => (
                <li class={`ctg ${pick?.d === d.index && pick.rank === r.rank ? 'on' : ''}`} key={`${d.index}-${r.rank}`}>
                  <button class="ctg-main" onClick={() => { flyToBranches([...(r.branch != null ? [r.branch] : []), ...r.ctg_branches]); H.pickAtc(d.index, r.rank) }}>
                    <span class="ctg-body">
                      <span class="item-t">{r.element}</span>
                      <span class="item-s">{r.contingency_id < 0 ? 'base case' : `after ${r.contingency}`} · OTDF {F.signedPct(r.otdf * 100, 1)}
                        {' '}· {F.mw(Math.abs(r.p0 ?? 0))} / {F.mw(r.limit)} MW
                        {r.ac && <> · <span class={`chip ${r.ac.status === 'converged' ? '' : 'warn'}`}>{H.acText(r.ac)}</span></>}</span>
                    </span>
                    <span class="num">{F.mw(r.mw)}</span>
                    <Bar value={r.mw ?? 0} max={maxMw} />
                  </button>
                </li>
              ))}
            </ul>
            {d.pre_existing.count > 0 && <p class="muted small">{F.count(d.pre_existing.count)} pair{d.pre_existing.count === 1 ? ' is' : 's are'} already over the limit
              in the direction this transfer pushes {d.pre_existing.count === 1 ? 'it' : 'them'} (worst: {d.pre_existing.rows[0]?.element}
              {d.pre_existing.rows[0] && d.pre_existing.rows[0].contingency_id >= 0 ? ` after ${d.pre_existing.rows[0].contingency}` : ''}): skipped, not limits.</p>}
          </div>
        )
      })}
      {pick && S.override.value && <p class="hint scopf-view" aria-live="polite">Map: {S.override.value.label} (click the row again for the solved flows).</p>}
    </Section>
  )
}

function TransferPanel() {
  const p = S.ptdf.value
  const net = S.network.value
  const { source, sink } = S.transferEnds.value
  const ready = !!source && !!sink
  // the suggested pair only where the case has those areas
  const areaNames = new Set(Object.values(net?.areas ?? {}).map((n) => n.toLowerCase()))
  const classic = areaNames.has('west') && areaNames.has('coast') ? ' (West → Coast is the classic Texas one)' : ''
  return (
    <div class="panel-body">
      <Section title="Transfer">
        <p class="hint">A 1 MW transfer from source to sink, spread over online units by capacity for areas.
          Lines show each branch's share (PTDF); particles show the incremental flow.</p>
        <EndPicker which="source" />
        <EndPicker which="sink" />
        {p && (
          <div class="row">
            <button class="btn primary" disabled={!ready} onClick={() => A.runPTDF()}><Icon.play size={14} /> Compute PTDF</button>
            <span class="muted">{F.ms(p.ms)} · one sparse solve</span>
          </div>
        )}
        {!p && (
          <EmptyState action={{ label: <><Icon.play size={14} /> Compute PTDF</>, disabled: !ready, title: ready ? undefined : 'Choose a source and a sink first',
            onClick: () => A.runPTDF() }}>No transfer yet: choose a source and a sink{classic}.</EmptyState>
        )}
      </Section>
      {p && net && (
        <>
          <FcitcSection />
          <Section title="Base case only">
            <div class="callout">
              <span class="callout-v">{p.limit.mw != null ? `${F.mw(p.limit.mw)} MW` : 'unlimited'}</span>
              {p.limit.branch != null
                ? <span class="callout-l">first limit on the base case: <button class="link" onClick={() => { const b = p.limit.branch!; S.selection.value = { kind: 'branch', id: b }; flyToBranches([b]) }}>{p.limit.label}</button></span>
                : <span class="callout-l">no rated branch limits this transfer on the base case</span>}
            </div>
            {!!p.limit.skipped_overloaded && <p class="muted small">{p.limit.skipped_overloaded} element{p.limit.skipped_overloaded > 1 ? 's' : ''} already over
              {p.limit.skipped_overloaded > 1 ? ' their ratings' : ' its rating'} in the base case {p.limit.skipped_overloaded > 1 ? 'are' : 'is'} skipped.</p>}
          </Section>
          <Section title="Most affected branches" aside={<span class="muted">max {F.pct(p.max_abs * 100)}</span>}>
            <ul class="list dense">
              {p.top.slice(0, 12).map((t) => (
                <li class="item">
                  <button class="item-main" onClick={() => { S.selection.value = { kind: 'branch', id: t.branch }; flyToBranches([t.branch]) }}>
                    <span class="item-t">{t.label}</span>
                    <span class="item-s">{F.kv(net.branches.kv[t.branch])}</span>
                  </button>
                  <span class="num">{F.signedPct(t.ptdf * 100)}</span>
                  <Bar value={Math.abs(t.ptdf)} max={p.max_abs} />
                </li>
              ))}
            </ul>
          </Section>
        </>
      )}
    </div>
  )
}

registerTool({
  id: 'transfer', title: 'Transfer', key: 't', order: 30, icon: Icon.transfer, Panel: TransferPanel, needs: 'physical cases',
  status: () => (S.ptdf.value ? { label: `PTDF · ${F.ms(S.ptdf.value.ms)}`, tone: 'ok' } : NOT_RUN),
  onActivate: () => {
    const net = S.network.value
    if (!net) return
    const ends = S.transferEnds.value
    if (!ends.source && !ends.sink) {
      const areas = Object.entries(net.areas)
      if (areas.length > 1) {
        const west = areas.find(([, n]) => /FWEST|WEST/.test(n)) || areas[0]
        const coast = areas.find(([, n]) => /COAST|HOUSTON/.test(n)) || areas[areas.length - 1]
        // a transfer PTDF is one sparse solve: setting the ends computes it
        A.setTransferEnds({ source: { kind: 'area', id: Number(west[0]), label: west[1] }, sink: { kind: 'area', id: Number(coast[0]), label: coast[1] } }, true)
        return
      }
    }
    if (!S.ptdf.value && S.transferEnds.value.source && S.transferEnds.value.sink) A.runPTDF(true)
  },
  onMapClick: (kind, id) => {
    const which = S.pickTarget.value
    const tp = S.topo.value
    const net = S.network.value
    if (!which || kind !== 'sub' || !tp || !net) return false
    const sub = tp.subs[id]
    let best = sub.buses[0]
    for (const b of sub.buses) if (net.buses.kv[b] > net.buses.kv[best]) best = b
    S.pickTarget.value = null
    A.setTransferEnds({ [which]: { kind: 'bus', id: net.buses.id[best], label: net.buses.name[best] } })
    return true
  },
})
