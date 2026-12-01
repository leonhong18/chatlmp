// Constraints (markets.constraints): the day's binding constraints by shadow-price mass, each flagged where a penalty
// band (a violation relaxation limit, not redispatch) set its price, so a $1,500 VRL is never read as congestion cost.
import { useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import type { ConstraintsDoc, MarketInfo } from '../api'
import { FILTER_MAX } from '../display'
import { Answered, money, perMwh, Sections, Tile, useOp } from './common'

export function ConstraintsPanel(props: { m: MarketInfo; day: string | null }) {
  const [q, setQ] = useState('')
  const a = useOp<ConstraintsDoc>('markets.constraints', { market: props.m.id, day: props.day, constraint: q || undefined, limit: 100 })
  return (
    <>
      <Answered a={a} what="Binding constraints" loading="Reading the day's binding constraints…">
        {(d) => (
          <>
            <div class="tiles mk-tiles">
              <Tile label={`Binding on ${d.day}`} value={F.count(d.total)} sub={`${F.count(d.binding_rows)} constraint-intervals in ${d.intervals} intervals`} />
              <Tile label="Penalty-priced" value={F.count(d.penalty_priced_rows)} tone={d.penalty_priced_rows ? 'warn' : ''}
                sub="constraint-intervals whose shadow price a penalty band set" />
              <Tile label="Shadow-price sign" value={d.shadow_sign > 0 ? 'posted = μ' : 'posted = −μ'} sub="μ ≥ 0 in its limiting direction" />
              <Tile label="Penalty classes" value={d.penalty_prices.length || '—'}
                sub={d.penalty_prices.map((p) => `${p.class}: ${p.prices.map((x) => money(x, d.currency, 0)).join(', ') || p.external}`).join(' · ') || 'none in the market definition'} />
            </div>
            <Card title="Constraints by shadow-price mass" aside={
              <input class="mk-filter" type="search" placeholder="Filter constraints" aria-label="Filter constraints" value={q} maxLength={FILTER_MAX.constraint}
                onChange={(e) => setQ((e.target as HTMLInputElement).value)} />}>
              <table class="ptbl mk-tbl">
                <thead><tr><th>Constraint</th><th>Intervals</th><th>Σ μ</th><th>Max μ</th><th>Mean μ</th><th>Limit</th><th>Penalty-priced</th></tr></thead>
                <tbody>{d.constraints.map((c) => (
                  <tr class={c.penalty_priced ? 'mk-pen' : ''}>
                    <td>{c.constraint}</td><td>{c.intervals}</td><td>{money(c.mass, d.currency, 0)}</td><td>{money(c.max_mu, d.currency)}</td><td>{money(c.mean_mu, d.currency)}</td>
                    <td>{c.limit_min == null ? '—' : c.limit_min === c.limit_max ? F.mw(c.limit_min) : `${F.mw(c.limit_min)}–${F.mw(c.limit_max)}`}</td>
                    <td>{c.penalty_priced ? <span class="mk-flag warn" title={`set by the ${c.penalty_class} penalty band`}>{c.penalty_priced} × {c.penalty_class}</span> : '—'}</td>
                  </tr>
                ))}</tbody>
              </table>
              {d.constraints.length < d.total && <p class="hint">Showing {d.constraints.length} of {d.total}.</p>}
              <p class="hint">μ is in {perMwh(d.currency)} per MW of flow, in the canonical sign. A penalty-priced μ is the price of relaxing the
                limit, set by the market's penalty table: leave it out of redispatch-cost reasoning.</p>
            </Card>
          </>
        )}
      </Answered>
      <Sections panel="constraints" />
    </>
  )
}
