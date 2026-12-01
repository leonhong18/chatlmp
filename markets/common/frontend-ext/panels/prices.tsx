// Price decomposition (markets.decompose, rung E0): does every published price add up from its components, is there
// one energy price per area and interval, do the aggregates recompute from their members; and every location's
// components at one interval, picked on the energy chart.
import { useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card, HourChart, Legend, useColors } from '@chatlmp/pages/chart'
import type { DecomposeDoc, MarketInfo } from '../api'
import { endLabels, FILTER_MAX } from '../display'
import { Answered, money, Notes, Ok, perMwh, Sections, Tile, useOp } from './common'

export function PricesPanel(props: { m: MarketInfo; day: string | null }) {
  const [pick, setPick] = useState<number | null>(null)
  const [q, setQ] = useState('')
  const a = useOp<DecomposeDoc>('markets.decompose', { market: props.m.id, day: props.day, limit: 40,
    interval: pick == null ? undefined : String(pick), location: q || undefined })
  return (
    <>
      <Answered a={a} what="Price decomposition" loading="Reading the day's published prices…">
        {(d) => <Decomposition d={d} m={props.m} pick={setPick} q={q} setQ={setQ} />}
      </Answered>
      <Sections panel="prices" />
    </>
  )
}

function Decomposition(props: { d: DecomposeDoc; m: MarketInfo; pick: (i: number) => void; q: string; setQ: (s: string) => void }) {
  const { d, m } = props
  const col = useColors()
  const cash = (v: number | null | undefined, digits = 2) => money(v, d.currency, digits)
  const at = d.intervals.indexOf(d.interval)
  const labels = endLabels(d.intervals, m.display_tz)  // interval ends, hour-ending style: midnight closing the day is 24:00
  const lines = d.energy_series.map((s, i) => ({ id: s.area, label: `${s.area} energy`, color: col.series[i % col.series.length], values: s.energy }))
  const comps = d.components
  const worst = d.aggregates.filter((x) => x.status === 'fail').length
  const span = Math.max(1, ...d.locations.flatMap((r) => comps.map((c) => Math.abs(Number(r[c] ?? 0)))))
  return (
    <>
      <div class="tiles mk-tiles">
        <Tile label={`E0 on ${d.day}`} value={<Ok ok={d.ok} />} sub={`${F.count(d.rows)} location-intervals from ${d.source}`} tone={d.ok ? 'ok' : 'warn'} />
        <Tile label="Identity |price − Σ components|" value={d.identity ? cash(d.identity.max_abs, 3) : 'implied'}
          sub={d.identity ? `${d.identity.failures} of ${F.count(d.identity.rows)} rows beyond ${cash(d.identity.tolerance, 3)}` : 'one component is the remainder'} />
        <Tile label="Energy price spread per area" value={cash(d.energy.max_spread, 3)} sub={`${d.energy.failures} of ${d.energy.groups} area-intervals off`} />
        <Tile label="Aggregates" value={d.aggregates.length ? `${d.aggregates.length - worst} / ${d.aggregates.length}` : '—'}
          sub={d.aggregates.length ? 'recompute from their members' : 'none recomputed'} tone={worst ? 'warn' : ''} />
      </div>
      <Notes reasons={d.reasons} notes={d.notes} />
      <div class="sb-grid">
        <Card title="Energy price by interval" aside={`interval ending, ${m.display_tz_label} · pick an interval`}>
          {lines.length ? (
            <>
              <Legend items={lines.map((l) => ({ label: l.label, color: l.color }))} />
              <HourChart lines={lines} fmt={(v) => cash(v)} xLabels={labels} tickEvery={Math.max(1, Math.ceil(labels.length / 8))} selected={at} onSelect={props.pick} ariaLabel="Energy price by interval" height={220} />
            </>
          ) : <p class="hint">No energy series.</p>}
        </Card>
        <Card title="Components over the day" aside={`min · mean · max, ${perMwh(d.currency)}`}>
          <table class="ptbl mk-tbl">
            <thead><tr><th>Component</th><th>Min</th><th>Mean</th><th>Max</th></tr></thead>
            <tbody>{['lmp', ...comps].map((c) => {
              const r = d.day_range[c]
              return <tr><td>{c === 'lmp' ? 'LMP' : c}</td><td>{cash(r?.min)}</td><td>{cash(r?.mean)}</td><td>{cash(r?.max)}</td></tr>
            })}</tbody>
          </table>
          {d.aggregates.length > 0 && (
            <>
              <div class="sub-h">Aggregates</div>
              <table class="ptbl mk-tbl">
                <thead><tr><th>Aggregate</th><th>Members</th><th>Largest residual</th><th>Status</th></tr></thead>
                <tbody>{d.aggregates.map((x) => (
                  <tr title={x.reason}><td>{x.id}</td><td>{x.members}</td><td>{cash(x.max_abs, 3)}</td><td><Ok ok={x.status !== 'fail'} yes={x.status} no="fail" /></td></tr>
                ))}</tbody>
              </table>
            </>
          )}
        </Card>
      </div>
      <Card title={`Locations, interval ending ${labels[at] ?? d.interval}`} aside={
        <input class="mk-filter" type="search" placeholder="Filter locations" aria-label="Filter locations" value={props.q} maxLength={FILTER_MAX.location}
          onChange={(e) => props.setQ((e.target as HTMLInputElement).value)} />}>
        <table class="ptbl mk-tbl">
          <thead><tr><th>Location</th><th>Area</th><th>LMP</th>{comps.map((c) => <th>{c}</th>)}<th aria-label="Components" /></tr></thead>
          <tbody>{d.locations.map((r) => (
            <tr>
              <td>{r.location}</td><td>{r.area}</td><td><b>{cash(r.lmp)}</b></td>
              {comps.map((c) => <td>{cash(r[c] as number | null)}</td>)}
              <td><Stack row={r} comps={comps} span={span} colors={col.series} /></td>
            </tr>
          ))}</tbody>
        </table>
        <p class="hint">Components in the canonical sign: congestion = −Σ SF·μ, loss = −ℓ·energy. Largest |congestion| first.</p>
      </Card>
    </>
  )
}

/** One location's components as signed bars around zero. */
function Stack(props: { row: Record<string, unknown>; comps: string[]; span: number; colors: string[] }) {
  const W = 120, H = 12, mid = W / 2
  let pos = mid, neg = mid
  return (
    <svg class="mk-stack" width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
      <line x1={mid} x2={mid} y1={0} y2={H} class="mk-axis" />
      {props.comps.map((c, i) => {
        const v = Number(props.row[c] ?? 0)
        const w = (Math.abs(v) / props.span) * (mid - 2)
        const x = v >= 0 ? pos : neg - w
        if (v >= 0) pos += w
        else neg -= w
        return <rect x={x} y={2} width={w} height={H - 4} fill={props.colors[i % props.colors.length]} />
      })}
    </svg>
  )
}
