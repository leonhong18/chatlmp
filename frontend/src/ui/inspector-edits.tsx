// The inspectors' editors, registered through ui/inspector-registry.ts (docs/guide/tools/network-view.md, "The
// inspector"): a branch's rating with derate picks against the case's own, its other ratings, its impedance and tap; a
// substation's units (dispatch, voltage setpoint, trip and start, a capacity derate, Pmin, energy cost) and its loads (MW,
// or a share of the case's); each unit and load also has Remove (ui/edit-forms.tsx, the Build tool's half here). Every change sends one existing op with absolute values: a pick, or a typed "80%", becomes
// MW or MVA first, so `chatlmp … --edit` runs exactly the same edit (`chatlmp edits`). It re-solves in the current mode
// and joins the undo history. The values come from the server for each history version (GET …/elements). While an edit
// request is in flight (S.editing) the fields hold still and the picks and buttons wait, so edits go one at a time.
import { useEffect, useState } from 'preact/hooks'
import type { ElementsPayload, GenInfo, LoadInfo, BusInfo, NowBase } from '../api'
import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { remove } from './edit-forms'
import { type InspectorProps, registerInspectorSection } from './inspector-registry'
import '../styles/edits.css'

const DERATES = [100, 90, 80, 50] // % of the case's rating or capacity
const LOAD_SHARES = [0, 50, 90, 110, 120] // % of the case's load

type Rows = { branch?: number[]; gen?: number[]; bus?: number[] }

/** The selected element's editable attributes (now and in the case), fetched for each history version; while a newer
 * version loads, the last one for the same element stays on screen, so a field keeps its node and its focus across the
 * edit it just sent. The network version stays out of the key: a patch bumps it with every attribute edit, and an added
 * or removed element re-fetches the payload, which clears the selection and this cache (actions.ts refreshNetwork). */
function useElementInfo(sel: string, rows: Rows): ElementsPayload | null {
  const n = S.network.value
  const head = `${n?.session}|${sel}|`
  const key = head + S.history.value.version
  useEffect(() => { if (n) void A.loadElements(key, rows) }, [key])
  const e = S.elementInfo.value
  return e && e.key.startsWith(head) ? e.data : null
}

/** What a substation's editors read: its units and its buses (with their loads). */
function subRows(idx: number): Rows {
  const tp = S.topo.value!
  const net = S.network.value!
  return { gen: net.gens.bus.flatMap((b, g) => (tp.busSub[b] === idx ? [g] : [])), bus: tp.subs[idx].buses }
}

const round = (v: number, d: number) => Math.round(v * 10 ** d) / 10 ** d
const same = (a: number, b: number, d: number) => Math.abs(a - b) < 0.5 * 10 ** -d

/** A typed value: a number (thousands separators allowed), or a share of the case's value ("80%"), which needs a case
 * value that is not 0 (a share of 0 is 0, never what was meant). A `rating`'s must be above 0, as the picks' are (a
 * share of an unrated branch's 0 would set its rating to 0); other values may be negative (a series capacitor's x, a
 * phase shift, storage's Pmin, an energy cost, a load that feeds in). */
export function parseValue(text: string, base: number | null | undefined, rating = false): number | null {
  const s = text.trim().replace(/,/g, '')
  if (!s) return null
  const share = s.endsWith('%')
  const v = Number(share ? s.slice(0, -1) : s)
  if (!isFinite(v)) return null
  if (!share) return v
  return hasBase(base, rating) ? (base! * v) / 100 : null
}

const hasBase = (base: number | null | undefined, rating: boolean): boolean =>
  base != null && isFinite(base) && (rating ? base > 0 : base !== 0)
const isShare = (text: string) => text.trim().endsWith('%')

// A rating this large is a file's "no limit" placeholder (Texas2k's Rate B and C are 9,999), not a limit to show
const SENTINEL = 9999
const realRating = (v: number | null | undefined) => v != null && v > 0 && v < SENTINEL
const UNRATED = { test: (v: number) => !(v > 0), word: 'unrated' }
const NO_RATING = { test: (v: number) => !realRating(v), word: 'none' }

function edited(p: NowBase | undefined, d: number): boolean {
  return !!p && p.base != null && p.now != null && !same(p.now, p.base, d)
}

/** One number: the value now (Enter applies a new one, Esc or leaving the field puts it back), and the case's value
 * beside it once an edit moved it. `none` names the values that mean "no value" (an unrated branch's 0): the field
 * shows its word instead of the number. `of` is what a typed share is a share of ("rating"), for the reason one is
 * refused when the case has none. */
function Num(props: { label: string; unit: string; pair: NowBase | undefined; digits: number; onCommit: (v: number) => void
  disabled?: boolean; title?: string; name: string; none?: { test: (v: number) => boolean; word: string }; of?: string }) {
  const p = props.pair
  const [text, setText] = useState<string | null>(null)
  const [why, setWhy] = useState<string | null>(null)
  const blank = (v: number | null | undefined) => v != null && !!props.none?.test(v)
  const shown = text ?? (p?.now != null && !blank(p.now) ? F.num(p.now, props.digits) : '')
  const busy = S.editing.value > 0
  const commit = () => {
    if (text == null || busy) return
    const base = blank(p?.base) ? null : p?.base // no share of a placeholder either
    const rating = !!props.none // the fields with a "no value" word are the ratings
    const v = parseValue(text, base, rating)
    if (v == null && isShare(text) && !hasBase(base, rating)) {
      // keep what was typed, and say why it was not applied
      const of = props.of ?? props.label.toLowerCase()
      setWhy(base === 0 && !rating ? `The case's ${of} is 0, so a share of it is 0: type a value in ${props.unit}`
        : `This case has no ${of} to take a share of: type a value in ${props.unit}`)
      return
    }
    // a typed share is sent as precisely as a pick (80% of 6.27 MVA is 5.02), a typed number as the field shows it
    const d = isShare(text) ? props.digits + 1 : props.digits
    setText(null)
    setWhy(null)
    if (v == null || (p?.now != null && same(v, p.now, d))) return
    props.onCommit(round(v, d))
  }
  const back = () => { setText(null); setWhy(null) }
  const ch = edited(p, props.digits)
  return (
    <label class={`ed-f ${ch ? 'edited' : ''}`} title={props.title}>
      <span class="ed-l">{props.label}</span>
      <span class="ed-in">
        <input inputMode="decimal" data-ed={props.name} aria-label={`${props.label}, ${props.unit}`} value={shown} disabled={props.disabled}
          placeholder={p?.now != null && blank(p.now) ? props.none!.word : undefined}
          readOnly={busy} aria-busy={busy || undefined} aria-invalid={why ? true : undefined}
          onInput={(e) => { setText((e.target as HTMLInputElement).value); setWhy(null) }} onBlur={back}
          onKeyDown={(e) => {
            if (e.key === 'Enter') { e.preventDefault(); commit() }
            if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); back() }
          }} />
        <small>{props.unit}</small>
      </span>
      {why && <span class="ed-why" role="alert">{why}</span>}
      {ch && <span class="ed-base">case {blank(p!.base) ? props.none!.word : F.num(p!.base, props.digits)}</span>}
    </label>
  )
}

/** Quick picks as a share of the case's value, each sent as the absolute MW or MVA it stands for. */
function Picks(props: { pair: NowBase | undefined; shares: number[]; digits: number; label: string; onPick: (v: number) => void; name: string
  min?: { value: number | null | undefined; why: string } }) {
  const p = props.pair
  const base = p?.base
  if (base == null || !(base > 0)) return null
  const floor = props.min?.value
  const busy = S.editing.value > 0
  return (
    <div class="ed-picks" role="group" aria-label={props.label}>
      {props.shares.map((s) => {
        // one decimal more than the field shows, so the share stays exact on a small unit (80% of 58.45 MW is 46.76)
        const v = round((base * s) / 100, props.digits + 1)
        const on = p?.now != null && same(p.now, v, props.digits + 1)
        const low = floor != null && v < floor - 1e-9 // a capacity below the unit's Pmin is refused: say so before
        return (
          <button type="button" class={`ed-pick ${on ? 'on' : ''}`} aria-pressed={on} data-pick={`${props.name}-${s}`} disabled={low || busy}
            title={low ? `${F.num(v, props.digits)} is below ${props.min!.why} (${F.num(floor, props.digits)}): lower it first`
              : `${s}% of the case's ${F.num(base, props.digits)}: ${F.num(v, props.digits)}`}
            onClick={() => { if (!on) props.onPick(v) }}>{s}%</button>
        )
      })}
    </div>
  )
}

const HINT = 'Enter applies; a percent (80%) is a share of the case’s value'

// ---- a branch ------------------------------------------------------------------------------------------------------
function BranchEdits(props: InspectorProps) {
  const k = props.id
  const net = S.network.value!
  const info = useElementInfo(`branch:${k}`, { branch: [k] })
  const b = info?.branch.find((x) => x.row === k)
  const rate0 = net.branches.rate[k]
  if (!b) return <div class="ed ed-branch"><dl class="kv"><dt>Rating</dt><dd>{rate0 > 0 ? `${F.mw(rate0)} MVA` : 'unrated'}</dd></dl></div>
  const v = b.values
  const set = (attrs: Record<string, number>) => A.edit({ op: 'set', branch: k, ...attrs })
  // Rate B and C only when either is a real limit, in the case or after an edit (never for 0 or the 9,999 placeholder)
  const extra = [v.rate_b, v.rate_c].some((p) => realRating(p.base) || realRating(p.now))
  const z = edited(v.r, 6) || edited(v.x, 6) || edited(v.b, 6) || edited(v.tap, 4) || edited(v.shift, 2)
  return (
    <div class="ed ed-branch">
      <div class="ed-row">
        <Num name="rate" label="Rating" unit="MVA" pair={v.rate} digits={1} onCommit={(x) => set({ rate: x })} none={UNRATED} of="rating"
          title={`Rate A, the limit every tool enforces (0 = unrated). ${HINT}`} />
        <Picks name="rate" pair={v.rate} shares={DERATES} digits={1} label="Derate the rating" onPick={(x) => set({ rate: x })} />
      </div>
      {extra && (
        <div class="ed-grid2">
          <Num name="rate_b" label="Rate B" unit="MVA" pair={v.rate_b} digits={1} onCommit={(x) => set({ rate_b: x })} none={NO_RATING} of="Rate B"
            title={HINT} />
          <Num name="rate_c" label="Rate C" unit="MVA" pair={v.rate_c} digits={1} onCommit={(x) => set({ rate_c: x })} none={NO_RATING} of="Rate C"
            title={HINT} />
        </div>
      )}
      <details class="ed-more" open={z || undefined}>
        <summary>
          <span>{b.transformer ? 'Impedance and tap' : 'Impedance'}</span>
          <small>{F.num(v.r.now, 5)} / {F.num(v.x.now, 5)} / {F.num(v.b.now, 4)} pu{b.transformer ? ` · tap ${F.num(v.tap.now, 4)}` : ''}</small>
        </summary>
        <div class="ed-grid3">
          <Num name="r" label="r" unit="pu" pair={v.r} digits={6} onCommit={(x) => set({ r: x })} title={`Series resistance, per unit on the system base. ${HINT}`} />
          <Num name="x" label="x" unit="pu" pair={v.x} digits={6} onCommit={(x) => set({ x })} title={`Series reactance, per unit (not 0): a new factorization. ${HINT}`} />
          <Num name="b" label="b" unit="pu" pair={v.b} digits={6} onCommit={(x) => set({ b: x })} title={`Total charging susceptance, per unit. ${HINT}`} />
        </div>
        {b.transformer && (
          <div class="ed-grid2">
            <Num name="tap" label="Tap" unit="ratio" pair={v.tap} digits={4} onCommit={(x) => set({ tap: x })} title="Off-nominal ratio on the from side; Enter applies" />
            <Num name="shift" label="Phase shift" unit="°" pair={v.shift} digits={2} onCommit={(x) => set({ shift: x })} title="Degrees; Enter applies" />
          </div>
        )}
      </details>
    </div>
  )
}

// ---- a substation's units -------------------------------------------------------------------------------------------
// a fuel chip only says something when the case names the fuel (the IEEE cases name none)
const known = (fuel: string | null | undefined) => !!fuel && !/^(unknown|none|)$/i.test(fuel.trim())

function Unit(props: { g: number; info: GenInfo | undefined }) {
  const g = props.g
  const net = S.network.value!
  const st = S.wstate.value
  const r = S.result.value
  const on = st ? st.gen_on[g] === 1 : net.gens.on0[g]
  const v = props.info?.values
  const live = props.info?.cost_editable !== false
  return (
    <div class={`ed-unit ${on ? '' : 'off'}`} data-gen={g}>
      <div class="ed-unit-h">
        {known(net.gens.fuel[g]) && <span class={`fuel f-${net.gens.fuel[g]}`}>{net.gens.fuel[g]}</span>}
        <span class="gen-p">{on ? F.mw1(r?.gen.p[g]) : 'off'} <small>/ {F.mw(st?.pmax[g])} MW</small></span>
        <button class={`btn sm ${on ? 'danger' : 'primary'}`} disabled={S.editing.value > 0} title={on ? 'Take the unit off (gen_status on=false)' : 'Put the unit back on'}
          onClick={() => A.edit({ op: 'gen_status', gen: g, on: !on })}>{on ? 'Trip' : 'Start'}</button>
        <button class="btn sm danger" data-act="remove-gen" disabled={S.editing.value > 0} title="Take the unit out of the network (remove): undo puts it back"
          onClick={() => void remove({ op: 'remove', gen: g })}>Remove</button>
      </div>
      <div class="ed-row">
        <Num name="pmax" label="Capacity" unit="MW" pair={v?.pmax} digits={1} onCommit={(x) => A.edit({ op: 'set', gen: g, pmax: x })}
          title={`Pmax: the most the unit can give. ${HINT}`} />
        <Picks name="pmax" pair={v?.pmax} shares={DERATES} digits={1} label="Derate the capacity" min={{ value: v?.pmin.now, why: 'the unit\u2019s Pmin' }}
          onPick={(x) => A.edit({ op: 'set', gen: g, pmax: x })} />
      </div>
      <div class="ed-grid2">
        <Num name="p" label="Dispatch" unit="MW" pair={v?.p} digits={1} onCommit={(x) => A.edit({ op: 'gen_p', gen: g, mw: x })}
          title="The unit's MW setpoint (the reference bus balances the change); Enter applies" />
        <Num name="v" label="Voltage setpoint" unit="pu" pair={v?.v} digits={3} onCommit={(x) => A.edit({ op: 'gen_v', gen: g, pu: x })}
          title="Per unit; Enter applies" />
        <Num name="pmin" label="Pmin" unit="MW" pair={v?.pmin} digits={1} onCommit={(x) => A.edit({ op: 'set', gen: g, pmin: x })}
          title={`The least the unit gives while on (negative for storage). ${HINT}`} />
        <Num name="cost" label="Energy cost" unit="$/MWh" pair={v?.cost} digits={2} disabled={!live}
          onCommit={(x) => A.edit({ op: 'set', gen: g, cost: x })}
          title={live ? 'The linear term of the unit’s cost curve, what the OPF prices it at; Enter applies'
            : `The ${props.info?.cost_model} cost model keeps its own prices: switch to studio costs (Solve tool) to edit them`} />
      </div>
    </div>
  )
}

function UnitEdits(props: InspectorProps) {
  const rows = subRows(props.id)
  const info = useElementInfo(`sub:${props.id}`, rows)
  if (!rows.gen?.length) return null
  return (
    <div class="ed ed-units">
      <h3 class="ed-h">Generators</h3>
      {rows.gen.map((g) => <Unit g={g} info={info?.gen.find((x) => x.row === g)} />)}
      <p class="muted small">{HINT}. The reference bus balances a dispatch change.</p>
    </div>
  )
}

// ---- a substation's loads -------------------------------------------------------------------------------------------
function Load(props: { bus: BusInfo; load: LoadInfo }) {
  const l = props.load
  const v = l.values
  // named by its bus, as a person finds it on the map; a bus with several loads numbers them (the key only on hover)
  const many = props.bus.loads.length > 1
  const name = many ? `${props.bus.label} · load ${props.bus.loads.indexOf(l) + 1}` : props.bus.label
  // a new MW keeps the case's power factor: the MVAr scale with it
  const send = (pd: number) => {
    const pb = v.pd.base, qb = v.qd.base
    const qd = pb && qb != null ? round((qb * pd) / pb, 2) : null
    A.edit({ op: 'set', load: l.key, pd: round(pd, 2), ...(qd != null ? { qd } : {}) })
  }
  return (
    <div class={`ed-load ${l.on ? '' : 'off'}`} data-load={l.key}>
      <div class="ed-row">
        <Num name="pd" label={name} unit="MW" pair={v.pd} digits={1} onCommit={send} of="load"
          title={`Load ${l.key}: its MW (its MVAr follow at the case's power factor). ${HINT}`} />
        <Picks name="pd" pair={v.pd} shares={LOAD_SHARES} digits={1} label="Scale the load" onPick={send} />
        <button class="btn sm danger rm" data-act="remove-load" disabled={S.editing.value > 0} title="Take the load out of the network (remove): undo puts it back"
          onClick={() => void remove({ op: 'remove', load: l.key })}>Remove</button>
      </div>
    </div>
  )
}

function LoadEdits(props: InspectorProps) {
  const rows = subRows(props.id)
  const info = useElementInfo(`sub:${props.id}`, rows)
  const buses = (info?.bus ?? []).filter((b) => b.loads.length)
  if (!buses.length) return null
  return (
    <div class="ed ed-loads">
      <h3 class="ed-h">Loads</h3>
      {buses.flatMap((b) => b.loads.map((l) => <Load bus={b} load={l} />))}
    </div>
  )
}

registerInspectorSection({ kind: 'branch', order: 10, block: true, Component: BranchEdits, id: 'edits-branch' })
registerInspectorSection({ kind: 'sub', order: 10, block: true, Component: UnitEdits, id: 'edits-units' })
registerInspectorSection({ kind: 'sub', order: 20, block: true, Component: LoadEdits, id: 'edits-loads' })
