// The back-cast scoreboard by rung (markets.backcast): E0 and E1 from the published prices, E2 from the stored re-clears
// (the view asks with `stored`, so opening it never starts a re-clear), each against the ladder's bars. E3 is not built:
// the op refuses it, and only a market whose ladder names E3 is offered it, labelled so.
import { useState } from 'preact/hooks'
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import { Seg } from '@chatlmp/ui/widgets'
import type { BackcastDoc, MarketInfo } from '../api'
import { Answered, Notes, Ok, perMwh, Sections, Tile, useOp } from './common'

const RUNGS = ['E0', 'E1', 'E2', 'E3'] as const
type Rung = (typeof RUNGS)[number]
const RUNG_TITLE: Record<Rung, string> = { E0: 'exact decomposition', E1: 'network at the point', E2: 'copper-plate energy price',
  E3: 'nodal re-clear (not built: the back-cast refuses it)' }

export function ScoreboardPanel(props: { m: MarketInfo }) {
  const m = props.m
  const own = RUNGS.filter((r) => m.ladder.some((x) => x.id === r) && r !== 'E3')
  const offered = RUNGS.filter((r) => r !== 'E3' || m.ladder.some((x) => x.id === r))
  const [rung, setRung] = useState<Rung>(own[0] ?? 'E0')
  const [days, setDays] = useState('7')
  const a = useOp<BackcastDoc>('markets.backcast', { market: m.id, rung, days: Number(days), stored: true, limit: 500 })
  const rungDef = m.ladder.find((x) => x.id === rung)
  return (
    <>
      <div class="mk-ctl">
        <Seg small label="Rung" value={rung} onChange={setRung}
          options={offered.map((r) => ({ id: r, label: r, title: `${r}: ${RUNG_TITLE[r]}${m.ladder.some((x) => x.id === r) ? '' : ' (not in this market\'s ladder)'}` }))} />
        <Seg small label="Days" value={days} onChange={setDays} options={['1', '7', '30'].map((d) => ({ id: d, label: `${d} d` }))} />
        {rungDef && <span class="mk-muted">{rungDef.metric} · bar: {rungDef.bar}</span>}
      </div>
      <Answered a={a} what={`The ${rung} scoreboard`} loading={`Scoring ${rung} over the last ${days} days…`}>
        {(d) => {
          const all = d.scores.filter((s) => s.hour_class === 'all')
          return (
            <>
              <div class="tiles mk-tiles">
                <Tile label={`${d.rung} over ${d.days.length} day${d.days.length === 1 ? '' : 's'}`} value={<Ok ok={d.ok} />}
                  sub={d.ok === null ? 'nothing enforced: report-only'
                    : d.bars.length ? `${d.bars.filter((b) => b.ok).length} of ${d.bars.length} bars pass` : `${(d.checked ?? []).length} checks, no bar`}
                  tone={d.ok ? 'ok' : d.ok === null ? '' : 'warn'} />
                <Tile label="Days scored" value={F.count(d.days.length)} sub={d.days.length ? `${d.days[0]} to ${d.days[d.days.length - 1]}` : 'none'} />
                <Tile label="Days without data" value={F.count(d.days_without_data.length)} sub={d.days_without_data[0]?.reason ?? '—'} />
                {d.variant && <Tile label="Variant" value={d.variant} sub="stored rows (re-clear with markets.backcast)" />}
              </div>
              <Notes notes={d.notes} />
              {d.bars.length > 0 && (
                <Card title="Bars" aside={`money metrics in ${perMwh(d.currency)}`}>
                  <table class="ptbl mk-tbl">
                    <thead><tr><th>Metric</th><th>Statistic</th><th>Value</th><th>Bar</th><th>n</th><th>Result</th></tr></thead>
                    <tbody>{d.bars.map((b) => (
                      <tr title={b.reason}><td>{b.metric}</td><td>{b.stat}</td><td>{F.num(b.value, 4)}</td>
                        <td>{b.stat === 'bias' ? `|bias| ≤ ${b.le}` : b.stat.startsWith('within_') ? `≥ ${b.le}` : `≤ ${b.le}`}</td><td>{b.n}</td><td><Ok ok={b.ok} /></td></tr>
                    ))}</tbody>
                  </table>
                </Card>
              )}
              <Card title="Scores by metric and hour class" aside={`|error| in ${perMwh(d.currency)} (ℓ and SF metrics in their own units)`}>
                {d.scores.length ? (
                  <table class="ptbl mk-tbl">
                    <thead><tr><th>Metric</th><th>Hour class</th><th>n</th><th>Median</th><th>MAE</th><th>p90</th><th>p99</th><th>Max</th><th>Bias</th></tr></thead>
                    <tbody>{[...all, ...d.scores.filter((s) => s.hour_class !== 'all')].map((s) => (
                      <tr class={s.hour_class === 'all' ? 'mk-all' : ''}><td>{s.metric}</td><td>{s.hour_class}</td><td>{F.count(s.n)}</td>
                        <td>{F.num(s.median, 4)}</td><td>{F.num(s.mae, 4)}</td><td>{F.num(s.p90, 4)}</td><td>{F.num(s.p99, 4)}</td>
                        <td>{F.num(s.max, 4)}</td><td>{F.num(s.bias, 4)}</td></tr>
                    ))}</tbody>
                  </table>
                ) : <p class="hint">Nothing scored in this window.</p>}
              </Card>
            </>
          )
        }}
      </Answered>
      <Sections panel="scoreboard" />
    </>
  )
}
