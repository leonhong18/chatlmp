// Reserves by requirement set (markets.params): each requirement's products, location set and sense, its quantity
// resolved on the day from the dated parameters (with the citation), or a published series. The structure comes
// from the market definition (markets.list), so a market without parameter tables still shows its sets.
import * as F from '@chatlmp/format'
import { Card } from '@chatlmp/pages/chart'
import type { MarketInfo, ParamsDoc, RequirementRow } from '../api'
import { quantityDigits } from '../display'
import { Marks, Refusal, Sections, Tile, useOp } from './common'
import { Loading } from '@chatlmp/ui/widgets'

/** The keys under a market's reserve prefix, without the other keys that start with the word. */
const reserveKeys = (d: ParamsDoc) => d.params.filter((p) => /^reserves?\./.test(p.key))

export function ReservesPanel(props: { m: MarketInfo; day: string | null }) {
  const m = props.m
  const a = useOp<ParamsDoc>('markets.params', { market: m.id, at: props.day, prefix: 'reserve', limit: 500 })  // one market writes reserve.*, another reserves.*
  const resolved = new Map((a.data?.requirements ?? []).map((r) => [r.id, r]))
  const sets = [...new Set(m.requirements.map((r) => r.locations))]
  return (
    <>
      <Marks doc={a.data} />
      <div class="tiles mk-tiles">
        <Tile label="Products" value={m.products.length || '—'} sub={m.products.map((p) => `${p.id} (${p.direction}, ${p.response_min == null ? 'no response window' : `${p.response_min} min`})`).join(' · ') || 'none defined'} />
        <Tile label="Requirements" value={m.requirements.length || '—'} sub={`over ${sets.length} location set${sets.length === 1 ? '' : 's'}`} />
        <Tile label="Parameters" value={a.data ? `${reserveKeys(a.data).length} keys` : a.error ? 'none' : '…'} sub={`reserve parameters in force on ${props.day ?? 'today'}`} />
      </div>
      {!m.requirements.length
        ? <p class="hint">The market definition has no reserve requirement.</p>
        : sets.map((set) => (
          <Card title={`Requirement set: ${set}`} aside={m.areas.some((x) => x.id === set) ? 'an area' : 'a location set'}>
            <table class="ptbl mk-tbl">
              <thead><tr><th>Requirement</th><th>Products</th><th>Sense</th><th>Kind</th><th>Quantity</th><th>Demand curve</th><th>Source</th></tr></thead>
              <tbody>{m.requirements.filter((r) => r.locations === set).map((r) => {
                const x: RequirementRow | undefined = resolved.get(r.id)
                return (
                  <tr>
                    <td>{r.id}</td><td>{r.products.join(', ')}</td><td>{r.sense === 'min' ? '≥' : '≤'}</td><td>{r.kind}</td>
                    <td><b>{x?.quantity == null ? '—' : typeof x.quantity === 'number' ? `${F.num(x.quantity, quantityDigits(x.quantity, x.unit))} ${x.unit ?? ''}` : String(x.quantity)}</b></td>
                    <td>{r.curve ?? '—'}</td>
                    <td title={x?.cite ? `${x.cite.doc} ${x.cite.version} ${x.cite.section}` : r.quantity}>
                      {x ? (x.cite ? `${x.cite.doc} ${x.cite.section}` : x.source) : <code>{r.quantity}</code>}</td>
                  </tr>
                )
              })}</tbody>
            </table>
          </Card>
        ))}
      {a.error && <Refusal error={a.error} what="Reserve parameters" onRetry={a.reload} />}
      {!a.data && !a.error && m.requirements.length > 0 && <Loading>Resolving the requirements on the day…</Loading>}
      <Sections panel="reserves" />
    </>
  )
}
