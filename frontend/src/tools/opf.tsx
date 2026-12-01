import { useEffect, useRef, useState } from 'preact/hooks'
import { api, type AsProduct, type CostsPayload, type CtgSets, type OPFPayload, type ScopfBlock, type ScopfOptions } from '../api'
import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { flyToBranches, unrated } from '../map/map'
import { Icon } from '../ui/icons'
import { Bar, Empty, EmptyState, Section, Seg, Slider, Stat } from '../ui/widgets'
import { NOT_RUN, registerTool } from './registry'

// The cost models a case can offer (the solver's model/costs.py; an upload adds "default" and "uploaded").
const COST_MODELS: Record<string, { label: string; title: string }> = {
  studio: { label: 'Fuel-based', title: 'Documented fuel-based marginal costs' },
  case: { label: 'Case file', title: 'The costs shipped in the case file' },
  default: { label: 'Default', title: 'Default costs for a model without any: priced like gas units of their size, or by fuel where known' },
  uploaded: { label: 'Uploaded', title: 'Costs loaded from a CSV, MATPOWER or PowerWorld file' },
}
export function costOptions(models: string[]) {
  return models.map((m) => ({ id: m, label: COST_MODELS[m]?.label ?? m, title: COST_MODELS[m]?.title }))
}

// A price above zero that rounds to $0.00 reads "< $0.01", so it never looks like no price beside "shadow price > 0".
const price = (v: number | null | undefined) => (v != null && v > 0 && v < 0.005 ? '< $0.01' : F.usd(v))

/** A SCOPF note in the panel's words. The notes serve the CLI and agents too: their pointers (a docs page, a CLI
 * flag, an edit op) are dropped, the monitored-voltage option is named by its control, and no field name in
 * backticks reaches the screen. */
export function plainNote(s: string): string {
  return s
    .replace(/\s*\([^()]*(?:`|docs\/|--)[^()]*\)/g, '')
    .replace(/monitor_min_kv (\d+(?:\.\d+)?)/g, (_, kv: string) => `Monitored ≥ ${F.kv(Number(kv))}`)
    .replace(/monitor_min_kv/g, 'the Monitored voltage')
    .replace(/`([^`]*)`/g, (_, w: string) => `“${w}”`)
    .replace(/\b[a-z]+(?:_[a-z0-9]+)+\b/g, (w) => w.replace(/_/g, ' '))
    .replace(/(^|[.!?:] )“([a-z])/g, (_, a: string, c: string) => `${a}“${c.toUpperCase()}`)
    .replace(/\s+([.,;])/g, '$1').replace(/\s{2,}/g, ' ').trim()
}

/** What a reader must know before trusting a SCOPF's prices: the result's own notes, or (from a server that sends none)
 * the same two derived from its counts. */
export function scopfNotes(sc: ScopfBlock, kv: number[]): string[] {
  if (sc.notes) return sc.notes.map(plainNote)
  const out: string[] = []
  if (sc.counts.monitored === 0) {
    out.push('Nothing monitored: no in-service branch is rated at this Monitored voltage, so no network limit constrains this dispatch and it equals a plain OPF.')
  }
  const n = sc.unenforced_pairs
  if (n > 0) {
    const up = S.defaultMonitorKv(kv)
    out.push(`${F.count(n)} pair${n === 1 ? '' : 's'} on penalty slack: no dispatch keeps ${n === 1 ? 'it' : 'them'} within limits, so λ and the LMPs `
      + `carry penalty prices (${sc.options.penalty === null ? 'by kV' : `${F.usd0(sc.options.penalty)}/MWh`}), not only offer prices.`
      + (up > (sc.options.monitor_min_kv ?? 0) ? ` To price from offers, set Monitored to ≥ ${F.kv(up)}.` : " Check those elements' ratings and the contingency set."))
  }
  return out
}

// "Load costs…": a CSV (bus,id,c2,c1,c0 or bus,id,cost), a MATPOWER .m or a PowerWorld .aux → the "uploaded" model.
function LoadCosts() {
  const input = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const sid = S.network.value?.session
  const [got, setRes] = useState<({ ok: true; p: CostsPayload; name: string } | { ok: false; message: string }) & { sid?: string } | null>(null)
  const res = got && got.sid === sid ? got : null // a result belongs to the case it was loaded into
  const load = async (f: File) => {
    setBusy(true)
    setRes(null)
    try {
      const p = await A.loadCosts(f)
      if (p) setRes({ ok: true, p, name: f.name, sid })
    } catch (e) {
      setRes({ ok: false, message: (e as Error).message, sid })
    } finally {
      setBusy(false)
    }
  }
  const n = res?.ok ? (res.p.report.counts['generator costs'] ?? Object.values(res.p.report.counts)[0] ?? 0) : 0
  const warns = res?.ok ? res.p.report.warnings : []
  return (
    <>
      <div class="row">
        <span class="row-l">Generator costs from a file</span>
        <button class="btn sm" disabled={busy} title="A CSV (bus,id,c2,c1,c0 or bus,id,cost), a MATPOWER .m or a PowerWorld .aux"
          onClick={() => input.current?.click()}>{busy ? 'Loading…' : 'Load costs…'}</button>
        <input ref={input} class="sr-only" type="file" accept=".csv,.m,.aux" aria-label="Cost file" tabIndex={-1}
          onChange={(e) => { const t = e.target as HTMLInputElement; const f = t.files?.[0]; t.value = ''; if (f) load(f) }} />
      </div>
      {res?.ok && (
        <p class="muted small cost-res" role="status">Costs for {F.count(n)} generator{n === 1 ? '' : 's'} loaded from {res.name}
          {warns.length > 0 && <span class="warn"> · {warns.map((w) => `${w.message}${w.count > 1 ? ` (${F.count(w.count)})` : ''}`).join('; ')}</span>}</p>
      )}
      {res && !res.ok && <p class="small cost-res warn" role="alert">Costs not loaded: {res.message}</p>}
    </>
  )
}

const MODES = [
  { id: 'base' as const, label: 'Base case', title: 'Least-cost dispatch within every branch limit, no contingencies' },
  { id: 'scopf' as const, label: 'Security-constrained', title: 'N-1 rows from shift factors solved on this topology, with optional reserves' },
]
const PRODUCTS: AsProduct[] = ['REGUP', 'REGDN', 'RRS', 'ECRS', 'NSPIN']
const PRODUCT_LABEL: Record<AsProduct, string> = { REGUP: 'Reg-Up', REGDN: 'Reg-Down', RRS: 'RRS', ECRS: 'ECRS', NSPIN: 'Non-Spin' }

function ScopfControls() {
  const net = S.network.value
  const o = S.scopfOptions.value
  const set = (patch: Partial<ScopfOptions>) => (S.scopfOptions.value = { ...o, ...patch })
  // an uploaded model may bring its own contingency list (.con)
  const [sets, setSets] = useState<CtgSets | null>(null)
  useEffect(() => {
    let live = true
    setSets(null)
    if (net?.imported) api.ctgSets(net.session).then((x) => live && setSets(x)).catch(() => {})
    return () => { live = false }
  }, [net?.session])
  const ctgOpts = [
    { id: 'n1' as const, label: 'N-1', title: 'Every in-service branch (outages that island buses are skipped and counted)' },
    ...(sets?.imported ? [{ id: 'imported' as const, label: 'Imported list', title: `${F.count(sets.imported.count)} contingencies from ${sets.imported.source ?? 'the .con file'}` }] : []),
    { id: 'none' as const, label: 'None', title: 'Base-case rows only' },
  ]
  // monitor every rated branch, or only the higher voltage classes of this case
  const kvOpts = [{ id: '0', label: 'All', title: 'Every rated branch in service' },
    ...S.monitorLevels(net?.buses.kv ?? []).map((v) => ({ id: String(v), label: `≥ ${F.kv(v)}`, title: `Only branches at ${F.kv(v)} and above` }))]
  return (
    <>
      {kvOpts.length > 1 && (
        <div class="row">
          <span class="row-l">Monitored</span>
          <Seg small label="Monitored voltage" value={String(o.monitor_min_kv ?? 0)} onChange={(v) => set({ monitor_min_kv: Number(v) })} options={kvOpts} />
        </div>
      )}
      <div class="row">
        <span class="row-l">Contingencies</span>
        <Seg small label="Contingency set" value={o.contingencies} onChange={(v) => set({ contingencies: v })} options={ctgOpts} />
      </div>
      <div class="row">
        <span class="row-l">Reserves</span>
        <Seg small label="Ancillary services" value={o.reserves} onChange={(v) => set({ reserves: v })} options={[
          { id: 'off', label: 'Off', title: 'Energy only' },
          { id: 'fixed', label: 'Fixed', title: "Buy a fixed amount of each product: a published annual plan's median, scaled to the case load" },
          { id: 'asdc', label: 'Demand curves', title: 'Buy each product along a demand curve rebuilt from the same plan' }]} />
      </div>
      <div class="row">
        <span class="row-l">λ reference</span>
        <Seg small label="Reference" value={o.reference} onChange={(v) => set({ reference: v })} options={[
          { id: 'slack', label: 'Slack bus', title: 'λ is the price at the case slack' },
          { id: 'load', label: 'Load', title: 'λ is the load-weighted price (a distributed reference); LMPs do not change' }]} />
      </div>
      <div class="row">
        <span class="row-l">Violation price</span>
        <Seg small label="Violation price" value={o.penalty === null ? 'attp' : 'cap'} onChange={(v) => set({ penalty: v === 'attp' ? null : 5000 })} options={[
          { id: 'attp', label: 'Penalty by kV', title: 'A penalty set by voltage class: $300k–$1.05M/MWh (an element pays once, on its worst contingency)' },
          { id: 'cap', label: '$5,000', title: 'One $5,000/MWh violation price, as the base-case OPF uses' }]} />
      </div>
    </>
  )
}

function ScopfResults({ o }: { o: OPFPayload }) {
  const sc = o.scopf!
  const pick = S.scopfPair.value
  const maxSp = Math.max(1e-6, ...sc.pairs.filter((p) => p.enforced).map((p) => p.shadow_price))
  const c = sc.counts
  const skipped = Object.entries(c.skipped).map(([k, n]) => `${F.count(n)} ${k}`).join(', ')
  const notes = scopfNotes(sc, S.network.value?.buses.kv ?? [])
  const rv = sc.reserves
  return (
    <>
      {!sc.certified && (
        <div class="banner warn" role="note">Stopped at {(sc.solver_status ?? sc.status) === 'Cancelled' ? 'your request' : 'the iteration limit'}: rows outside the LP are still
          violated by up to {F.mw1(sc.max_violation_mw)} MW, so this dispatch is not yet secure.</div>
      )}
      {notes.length > 0 && <div class="banner warn scopf-notes" role="note">{notes.map((n, i) => <>{i > 0 && <br />}{n}</>)}</div>}
      <div class="stats">
        <Stat label={sc.reference === 'load' ? 'λ (load reference)' : 'System λ'} value={price(sc.lambda)} unit="/MWh" />
        <Stat label="Load-weighted LMP" value={price(sc.lmp_load_weighted)} unit="/MWh" />
        <Stat label="LMP range" value={`${price(o.summary.lmp_min)} – ${price(o.summary.lmp_max)}`} />
        <Stat label="Production cost" value={F.usd0(sc.cost_per_h)} unit="/h" />
        <Stat label="Binding pairs" value={F.count(sc.binding_pairs)} tone={sc.binding_pairs ? 'warn' : 'ok'} />
        <Stat label="Iterations" value={`${c.iterations}${sc.certified ? ' ✓' : ''}`} tone={sc.certified ? 'ok' : 'warn'} />
      </div>
      {rv && (
        <Section title={`Reserves · ${rv.demand === 'asdc' ? 'demand curves' : 'fixed requirements'}`}>
          <table class="tbl" aria-label="Reserve prices">
            <thead><tr><th>Product</th><th>MCPC $/MW</th><th>Cleared MW</th><th>Plan MW</th></tr></thead>
            <tbody>{PRODUCTS.map((q) => (
              <tr><td>{PRODUCT_LABEL[q]}</td><td>{F.usd(rv.mcpc[q])}</td><td>{F.mw(rv.cleared_mw[q])}</td><td>{F.mw(rv.requirement_mw[q])}</td></tr>
            ))}</tbody>
          </table>
        </Section>
      )}
      <Section title="Binding (element, contingency) pairs · shadow prices">
        {sc.pairs.length === 0 && <Empty>No limit binds before or after any contingency: one price everywhere.</Empty>}
        <ul class="ctg-list" aria-label="Binding pairs">
          {sc.pairs.map((p, i) => (
            <li class={`ctg ${pick?.index === i ? 'on' : ''}`} key={`${p.element}|${p.contingency_id}`}>
              <button class="ctg-main" onClick={() => {
                if (pick?.index === i) { A.selectScopfPair(null); return }
                flyToBranches([...p.element_branches, ...p.outaged_branches])
                A.selectScopfPair(i)
              }}>
                <span class="ctg-body">
                  <span class="item-t">{p.element}</span>
                  <span class="item-s">{p.contingency_id < 0 ? 'base case' : `after ${p.contingency}`}
                    {p.kv ? ` · ${F.kv(p.kv)}` : ''} · {F.mw(Math.abs(p.flow))} / {F.mw(p.limit)} MW
                    {!p.enforced ? <> · <span class="chip warn" title={`Over by ${F.mw1(p.violation)} MW at the ${F.usd0(p.penalty)}/MWh penalty`}>over {F.mw1(p.violation)} MW</span></> : ''}
                  </span>
                </span>
                <span class="num">{price(p.shadow_price)}</span>
                {p.enforced && <Bar value={p.shadow_price} max={maxSp} />}
              </button>
            </li>
          ))}
        </ul>
        {pick && S.override.value && <p class="hint scopf-view" aria-live="polite">Map: {S.override.value.label} (click the pair again for the dispatch's own flows).</p>}
        {sc.pairs_total > sc.pairs.length && <p class="muted small">Showing the top {F.count(sc.pairs.length)} of {F.count(sc.pairs_total)}.</p>}
      </Section>
      <p class="muted small scopf-foot">{F.count(c.monitored)} monitored × {F.count(c.active)} contingencies{skipped ? ` (${skipped} skipped)` : ''}
        {' '}· {F.count(c.pairs_checked)} pairs checked · {F.count(c.rows)} rows · {F.ms(sc.timings.total_ms)}</p>
    </>
  )
}

/** What a reader must know before trusting a base-case OPF's prices: the branch limits the LP relaxed at its penalty
 * (the result's `relaxed_limits`, `relaxed_mw`), or null when it relaxed none. */
export function relaxedNote(o: OPFPayload): string | null {
  const n = o.summary.relaxed_limits ?? 0
  if (n <= 0) return null
  const one = n === 1
  return `${F.count(n)} branch limit${one ? '' : 's'} relaxed at the penalty (${F.mw1(o.summary.relaxed_mw ?? 0)} MW over in total): `
    + `the least-cost dispatch pays the penalty rather than keep ${one ? 'it' : 'them'}, so λ and the LMPs carry penalty prices, not only offer prices.`
}

/** The SCOPF chip when pairs stay over their limit at the penalty: how many, as the base OPF's status says it. */
export function scopfPenaltyLabel(unenforced: number): string {
  return `SCOPF · ${F.count(unenforced)} limit${unenforced === 1 ? '' : 's'} relaxed at penalty`
}

function BaseResults({ o }: { o: OPFPayload }) {
  const maxMu = Math.max(1e-6, ...o.binding.map((b) => b.mu))
  const relaxed = relaxedNote(o)
  return (
    <>
      {relaxed && <div class="banner warn opf-relaxed" role="note">{relaxed}</div>}
      <div class="stats">
        <Stat label="System λ" value={price(o.summary.lambda)} unit="/MWh" />
        <Stat label="Load-weighted LMP" value={price(o.summary.lmp_load_weighted)} unit="/MWh" />
        <Stat label="LMP range" value={`${price(o.summary.lmp_min)} – ${price(o.summary.lmp_max)}`} />
        <Stat label="Production cost" value={F.usd0(o.summary.cost_per_h)} unit="/h" />
        <Stat label="Congestion rent" value={F.usd0(o.summary.congestion_rent)} unit="/h" />
        <Stat label="Binding" value={String(o.summary.binding)} tone={o.summary.binding ? 'warn' : 'ok'} />
      </div>
      <Section title="Binding constraints · shadow prices">
        {o.binding.length === 0 && <Empty>{unrated() ? 'This case has no branch ratings, so no limit can bind: one price everywhere.'
          : 'No branch limit binds: one price everywhere.'}</Empty>}
        <ul class="list dense">
          {o.binding.map((b) => (
            <li class="item">
              <button class="item-main" onClick={() => { S.selection.value = { kind: 'branch', id: b.branch }; flyToBranches([b.branch]) }}>
                <span class="item-t">{b.label}</span>
                <span class="item-s">{F.kv(b.kv)} · {F.mw(Math.abs(b.flow))} / {F.mw(b.limit)} MW{b.violation > 0.01 ? ` · over by ${F.mw1(b.violation)}` : ''}</span>
              </button>
              <span class="num">{price(b.mu)}</span>
              <Bar value={b.mu} max={maxMu} />
            </li>
          ))}
        </ul>
      </Section>
    </>
  )
}

// A dispatch priced at zero everywhere on the case file's own costs: public cases often ship placeholder costs.
const zeroPrices = (o: OPFPayload) => o.summary.cost_model === 'case' && Math.abs(o.summary.lambda) < 0.005
  && o.bus.lmp.every((v) => v == null || Math.abs(v) < 0.005)

function OPFPanel() {
  const o = S.opf.value
  const net = S.network.value
  const st = S.wstate.value
  const mode = S.opfMode.value
  const prog = S.scopfProgress.value
  const [wind, setWind] = useState<number | null>(null)
  if (!net || !st) return null
  const shown = o && (mode === 'scopf') === !!o.scopf ? o : null // a result of the other mode stays on the map only
  return (
    <div class="panel-body">
      <Section title={mode === 'scopf' ? 'Security-constrained dispatch' : 'DC optimal power flow'}>
        <div class="row">
          <span class="row-l">Mode</span>
          <Seg small label="OPF mode" value={mode} options={MODES}
            onChange={(m) => { S.opfMode.value = m; A.selectScopfPair(null); A.runOPF() }} />
        </div>
        {mode === 'base'
          ? <p class="hint">Least-cost dispatch subject to branch limits (lossless DC network model).
              LMP = λ − Σ shift factor × shadow price.</p>
          : <p class="hint">The same dispatch, also secure against every contingency: post-contingency rows use shift factors
              solved from this topology, added only where violated. Energy can be co-optimised with five reserve products,
              which follow a published market design.</p>}
        {net.case.has_renewables && (
          <Slider label="Wind availability" value={wind ?? S.windShare()} min={0} max={1} step={0.05}
            format={(v) => `${Math.round(v * 100)}%`} onInput={setWind}
            onCommit={(v) => { setWind(null); A.edit({ op: 'renewables', fraction: v }) }} />
        )}
        {net.case.cost_models.length > 1 && (
          <div class="row">
            <span class="row-l">Costs</span>
            <Seg small label="Cost model" value={st.cost_model} onChange={(m) => A.edit({ op: 'cost_model', model: m })}
              options={costOptions(net.case.cost_models)} />
          </div>
        )}
        {st.cost_model === 'default' && net.imported?.cost_notice && <div class="banner warn" role="note">{net.imported.cost_notice}</div>}
        <LoadCosts />
        {mode === 'scopf' && <ScopfControls />}
        {(prog || shown) && <div class="row">
          {prog
            ? <>
                <span class="muted" role="status">Iteration {prog.iteration || 1} · {F.count(prog.rows)} rows · {F.count(prog.violations)} violated</span>
                <button class="btn sm" onClick={() => A.cancelSCOPF()}>Cancel</button>
              </>
            : <>
                <button class="btn primary" onClick={() => A.runOPF()}><Icon.play size={14} /> {mode === 'scopf' ? 'Run SCOPF' : 'Run OPF'}</button>
                {shown && <span class="muted">{shown.status} · {F.ms(shown.summary.solve_ms)} · HiGHS</span>}
              </>}
        </div>}
      </Section>
      {shown && zeroPrices(shown) && (
        <p class="hint zero-prices">Every price is about $0 with this case's own costs: the units on the margin cost nothing to run,
          as with placeholder costs. {net.case.cost_models.includes('studio') ? 'Use Fuel-based costs' : 'Load costs from a file'} for meaningful prices.</p>
      )}
      {shown?.scopf && <ScopfResults o={shown} />}
      {shown && !shown.scopf && <BaseResults o={shown} />}
      {!shown && !prog && (
        <EmptyState action={{ label: <><Icon.play size={14} /> {mode === 'scopf' ? 'Run SCOPF' : 'Run OPF'}</>, onClick: () => A.runOPF() }}>
          {mode === 'scopf' ? 'No secure dispatch yet: LMPs with the (element, contingency) pairs that set them.'
            : 'No dispatch yet: LMPs as a contour, with the constraints that set them.'}</EmptyState>
      )}
    </div>
  )
}

registerTool({
  id: 'opf', title: 'OPF', key: 'p', order: 50, icon: Icon.opf, Panel: OPFPanel, needs: 'physical cases',
  status: () => {
    const o = S.opf.value
    if (S.scopfProgress.value) return { label: 'SCOPF running', tone: 'busy' }
    if (!o) return NOT_RUN
    if (o.scopf) {
      // "certified" only for a real optimum: not on penalty prices, nor when nothing was monitored
      const sc = o.scopf
      if (!sc.certified) return { label: `SCOPF ${sc.status}`, tone: 'warn' }
      if (sc.unenforced_pairs > 0) return { label: scopfPenaltyLabel(sc.unenforced_pairs), tone: 'warn' }
      if (sc.counts.monitored === 0) return { label: 'SCOPF · nothing monitored', tone: 'warn' }
      return { label: 'SCOPF certified', tone: 'ok' }
    }
    // the status says how many limits were relaxed at their penalty ("Optimal (3 limits relaxed at penalty)"): ok only
    // for an optimum within every limit
    const optimal = (o.solver_status ?? o.status) === 'Optimal' && !(o.summary.relaxed_limits ?? 0)
    return { label: o.status, tone: optimal ? 'ok' : 'warn' }
  },
  // ~60 ms on Texas2k (the security-constrained mode ~0.4 s, as a job): run on open so the LMP surface is there.
  onActivate: () => { if (!S.opf.value && !S.busy.value) A.runOPF() },
})
