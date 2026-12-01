// The Build tool (key Z; docs/flexibility.md, "The Build tool"): add a unit, a load or a bus at a station, a substation
// on empty map, or a line or transformer between two stations (Connect); take any of them away from the inspectors
// (ui/edit-forms.tsx). Each change is one of the CLI's ops (`add_gen`, `add_load`, `add_bus`, `add_branch`, `remove`),
// applied, solved and undone like every edit, and listed in the edit list: "Your changes" here is that list, its added
// and removed elements first. After a change the lines show the Δ since it, what it added pulses, and one line reads the
// before and after (the load-weighted LMP, max loading, overloads); an edit that cuts loaded buses off says so and
// offers Connect.
import type { ComponentChildren } from 'preact'
import { effect } from '@preact/signals'
import { useEffect, useRef, useState } from 'preact/hooks'
import type { Network } from '../api'
import * as F from '../format'
import * as S from '../store'
import { EditActions, EditItems, structural } from '../ui/edit-list'
import { Icon } from '../ui/icons'
import { EmptyState, Section, Seg } from '../ui/widgets'
import * as B from './build-api'
import { registerTool } from './registry'
import '../ui/edit-forms' // its inspector parts: Remove, Remove bus…, Add here
import '../styles/build.css'

// ---- form fields ---------------------------------------------------------------------------------------------------
function Field(props: { label: string; name: string; value: string; onInput: (v: string) => void; unit?: string; wide?: boolean
  title?: string; placeholder?: string; inputRef?: { current: HTMLInputElement | null }; numeric?: boolean }) {
  return (
    <label class={`bf ${props.wide ? 'bf-wide' : ''}`} title={props.title}>
      <span class="bf-l">{props.label}</span>
      <span class="bf-in">
        <input ref={props.inputRef} name={props.name} data-bf={props.name} value={props.value} placeholder={props.placeholder}
          inputMode={props.numeric ? 'decimal' : undefined} aria-label={props.unit ? `${props.label}, ${props.unit}` : props.label}
          onInput={(e) => props.onInput((e.target as HTMLInputElement).value)} />
        {props.unit && <small>{props.unit}</small>}
      </span>
    </label>
  )
}

function Pick(props: { label: string; name: string; value: string; options: [string, string][]; onChange: (v: string) => void; title?: string
  wide?: boolean }) {
  return (
    <label class={`bf ${props.wide ? 'bf-wide' : ''}`} title={props.title}>
      <span class="bf-l">{props.label}</span>
      <select name={props.name} data-bf={props.name} value={props.value} aria-label={props.label}
        onChange={(e) => props.onChange((e.target as HTMLSelectElement).value)}>
        {props.options.map(([v, l]) => <option value={v}>{l}</option>)}
      </select>
    </label>
  )
}

/** A number typed in a field: thousands separators allowed; empty is null. */
const value = (s: string): number | null => {
  const t = s.trim().replace(/,/g, '')
  if (!t) return null
  const v = Number(t)
  return isFinite(v) ? v : NaN
}

/** One form: Enter in any field applies (the submit button), Esc puts the panel back to its pick; a refusal shows under
 * the fields, with the server's own fix. `focus` is the field that takes the caret when the form opens. */
function Form(props: { id: string; submit: string; onSubmit: () => Promise<string | null>; children: ComponentChildren
  more?: ComponentChildren; note?: ComponentChildren; focus?: { current: HTMLInputElement | null } }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { setError(null); requestAnimationFrame(() => { props.focus?.current?.focus(); props.focus?.current?.select() }) }, [props.id])
  return (
    <form class="build-form" data-form={props.id} onSubmit={async (e) => {
      e.preventDefault()
      if (busy || S.editing.value) return
      setBusy(true)
      try { setError(await props.onSubmit()) } finally { setBusy(false) }
    }} onKeyDown={(e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); (document.activeElement as HTMLElement | null)?.blur(); B.target.value = null; B.ends.value = { a: null, b: null } }
    }}>
      <div class="bf-row">{props.children}</div>
      {props.note && <p class="muted small bf-note">{props.note}</p>}
      {props.more && <details class="ed-more bf-more"><summary><span>More</span></summary><div class="bf-row">{props.more}</div></details>}
      {error && <p class="bf-error" role="alert">{error}</p>}
      <div class="bf-actions">
        <button class="btn primary sm" type="submit" disabled={busy || S.editing.value > 0}>{props.submit}</button>
        <span class="muted small">Enter applies · Esc cancels · {MOD}Z undoes</span>
      </div>
    </form>
  )
}

const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl+'

/** Whether a typed number is usable: `null` when the field may stay empty, else the problem. */
function bad(label: string, v: number | null, opt: { min?: number; above?: number; empty?: boolean } = {}): string | null {
  if (v == null) return opt.empty ? null : `${label}: a number`
  if (!isFinite(v)) return `${label}: not a number`
  if (opt.min != null && v < opt.min) return `${label}: at least ${opt.min}`
  if (opt.above != null && !(v > opt.above)) return `${label}: above ${opt.above}`
  return null
}

const kvOf = (net: Network, b: number) => F.kv(net.buses.kv[b])
/** A station's buses, highest voltage first, as "115 kV · Troy 2 115": the bus number only where two would read alike. */
function busOptions(net: Network, buses: number[]): [string, string][] {
  const label = (b: number) => `${kvOf(net, b)} · ${net.buses.name[b]}`
  const seen = new Map<string, number>()
  for (const b of buses) seen.set(label(b), (seen.get(label(b)) ?? 0) + 1)
  return [...buses].sort((a, b) => net.buses.kv[b] - net.buses.kv[a])
    .map((b) => [net.buses.key?.[b] ?? String(b), seen.get(label(b))! > 1 ? `${label(b)} (bus ${net.buses.id[b]})` : label(b)])
}
const busByKey = (net: Network, key: string) => net.buses.key?.indexOf(key) ?? -1

// ---- at a station: a unit, a load or a bus ---------------------------------------------------------------------------
function UnitForm(props: { idx: number }) {
  const net = S.network.value!
  const sub = S.topo.value!.subs[props.idx]
  const auto = B.nextName(net.gens.key, 'New unit')
  const [name, setName] = useState<string | null>(null)
  const [mw, setMw] = useState('100')
  const [fuel, setFuel] = useState('gas')
  const [bus, setBus] = useState<string | null>(null)
  const [p, setP] = useState('')
  const [pmin, setPmin] = useState('')
  const [v, setV] = useState('')
  const [cost, setCost] = useState('')
  const ref = useRef<HTMLInputElement>(null)
  const opts = busOptions(net, sub.buses)
  const at = bus && opts.some((o) => o[0] === bus) ? bus : opts[0]?.[0]
  const storage = fuel === 'storage'
  const cap = value(mw)
  const table = B.fuelCost(net, storage ? 'other' : fuel, cap ?? 0)
  const dispatch = value(p) ?? (storage ? 0 : cap)
  const submit = async () => {
    const c = value(cost)
    const pm = value(pmin)
    const err = bad('Capacity', cap, { above: 0 }) ?? bad('Dispatch', value(p), { empty: true }) ?? bad('Pmin', pm, { empty: true })
      ?? bad('Voltage setpoint', value(v), { empty: true, min: 0.5 }) ?? bad('Energy cost', c, { empty: true })
    if (err) return err
    const b = busByKey(net, at)
    const op: Record<string, unknown> = { op: 'add_gen', name: (name ?? auto).trim(), bus: net.buses.id[b], pmax: cap, fuel }
    if (storage) op.storage = true
    if (pm != null && !storage) op.pmin = pm
    if (dispatch != null) op.p = dispatch
    if (value(v) != null) op.v = value(v)
    const price = c ?? table
    if (price != null) op.cost = price
    const r = await B.send(op)
    if (!r.ok) return r.error
    setName(null)
    return null
  }
  return (
    <Form id={`unit-${props.idx}`} submit="Add unit" onSubmit={submit} focus={ref}
      note={<>Runs at {F.mw1(dispatch)} MW{storage ? ' (it charges and discharges; no state of charge is modelled)' : ' (full output; the reference bus balances it)'}
        {table != null && value(cost) == null ? <> · energy cost {F.usd(table)}/MWh from {net.typical?.fuel.source}</> : null}</>}
      more={<>
        <Pick label="Bus" name="bus" value={at} options={opts} onChange={setBus} />
        <Field label="Dispatch" name="p" unit="MW" numeric value={p} placeholder={F.mw1(storage ? 0 : cap)} onInput={setP} />
        {!storage && <Field label="Pmin" name="pmin" unit="MW" numeric value={pmin} placeholder="0" onInput={setPmin} />}
        <Field label="Voltage setpoint" name="v" unit="pu" numeric value={v} placeholder="1.000" onInput={setV} />
        <Field label="Energy cost" name="cost" unit="$/MWh" numeric value={cost} placeholder={table != null ? F.num(table, 2) : ''} onInput={setCost} />
      </>}>
      <Field label="Name" name="name" wide value={name ?? auto} onInput={setName} />
      <Field label="Capacity" name="mw" unit="MW" numeric value={mw} onInput={setMw} inputRef={ref} />
      <Pick label="Fuel" name="fuel" value={fuel} options={B.FUELS} onChange={setFuel} />
    </Form>
  )
}

function LoadForm(props: { idx: number }) {
  const net = S.network.value!
  const sub = S.topo.value!.subs[props.idx]
  const auto = B.nextName(net.loads?.key, 'New load')
  const [name, setName] = useState<string | null>(null)
  const [mw, setMw] = useState('50')
  const [bus, setBus] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const ref = useRef<HTMLInputElement>(null)
  const opts = busOptions(net, sub.buses)
  // the bus that already carries the station's load, else its highest voltage
  const loaded = [...sub.buses].sort((a, b) => net.buses.pd[b] - net.buses.pd[a])[0]
  const dflt = net.buses.pd[loaded] > 0 ? net.buses.key?.[loaded] ?? opts[0]?.[0] : opts[0]?.[0]
  const at = bus && opts.some((o) => o[0] === bus) ? bus : dflt
  const submit = async () => {
    const pd = value(mw), qd = value(q)
    const err = bad('Load', pd) ?? bad('Reactive', qd, { empty: true })
    if (err) return err
    const op: Record<string, unknown> = { op: 'add_load', name: (name ?? auto).trim(), bus: net.buses.id[busByKey(net, at)], pd }
    if (qd != null) op.qd = qd
    const r = await B.send(op)
    if (!r.ok) return r.error
    setName(null)
    return null
  }
  return (
    <Form id={`load-${props.idx}`} submit="Add load" onSubmit={submit} focus={ref}
      note="Its MVAr follow the bus's own power factor (0.2 × MW on a bus without load)."
      more={<Field label="Reactive" name="qd" unit="MVAr" numeric value={q} placeholder="the bus's power factor" onInput={setQ} />}>
      <Field label="Name" name="name" wide value={name ?? auto} onInput={setName} />
      <Field label="Load" name="mw" unit="MW" numeric value={mw} onInput={setMw} inputRef={ref} />
      <Pick label="Bus" name="bus" value={at} options={opts} onChange={setBus} />
    </Form>
  )
}

function BusForm(props: { idx: number; onAdded: (key: string) => void }) {
  const net = S.network.value!
  const sub = S.topo.value!.subs[props.idx]
  const have = new Set(sub.buses.map((b) => Math.round(net.buses.kv[b])))
  const free = B.KV_CLASSES.filter((k) => !have.has(k))
  const top = Math.max(...sub.buses.map((b) => net.buses.kv[b]))
  const dflt = free.find((k) => k < top) ?? free[free.length - 1] ?? 138
  const [kv, setKv] = useState<string | null>(null)
  const [name, setName] = useState<string | null>(null)
  const [num, setNum] = useState<string | null>(null)
  const ref = useRef<HTMLInputElement>(null)
  const k = value(kv ?? String(dflt))
  const auto = B.unique(net.buses.key, `${sub.name} ${k != null && isFinite(k) ? F.kv(k).replace(' kV', '') : ''}`.trim())
  const number = num ?? String(B.freeBusNumber(net))
  const submit = async () => {
    const n = value(number)
    const err = bad('Voltage', k, { above: 0 }) ?? bad('Bus number', n, { min: 1 })
    if (err) return err
    const nm = (name ?? auto).trim()
    const r = await B.send({ op: 'add_bus', name: nm, number: n, kv: k, sub: net.buses.id[sub.buses[0]] })
    if (!r.ok) return r.error
    setName(null); setNum(null)
    props.onAdded(nm)
    return null
  }
  return (
    <Form id={`bus-${props.idx}`} submit="Add bus" onSubmit={submit} focus={ref}
      note={`A new voltage level at ${sub.name}: its station, place, area and zone. Connect it with a transformer next.`}
      more={<Field label="Bus number" name="number" numeric value={number} onInput={setNum} />}>
      <Field label="Voltage" name="kv" unit="kV" numeric value={kv ?? String(dflt)} onInput={setKv} inputRef={ref}
        title={`Classes not at this station yet: ${free.join(', ')} kV`} />
      <Field label="Name" name="name" wide value={name ?? auto} onInput={setName} />
    </Form>
  )
}

function AtStation(props: { idx: number }) {
  const net = S.network.value!
  const tp = S.topo.value!
  const sub = tp.subs[props.idx]
  const [what, setWhat] = useState<'unit' | 'load' | 'bus'>('unit')
  const [added, setAdded] = useState<string | null>(null)
  const linked = sub.buses.some((b) => net.branches.f.some((f, k) => (f === b || net.branches.t[k] === b) && tp.busSub[f] !== tp.busSub[net.branches.t[k]]))
  const nb = added && B.subOf(added) === props.idx ? busByKey(net, added) : -1
  const fresh = nb >= 0 && !net.branches.f.some((f, k) => f === nb || net.branches.t[k] === nb) ? added : null
  return (
    <div class="build-at" data-sub={props.idx}>
      <header class="build-at-h">
        <span class="insp-kind">At</span>
        <h3 class="build-at-t">{sub.name}</h3>
        <span class="muted small">{[...new Set(sub.buses.map((b) => net.buses.kv[b]))].sort((a, b) => b - a).map((k) => F.kv(k)).join(' · ')}</span>
      </header>
      {!linked && (
        <div class="status build-warn build-note">
          <b>Not connected to the grid yet</b>
          <span>Draw a line or transformer from it to another station.</span>
          <button class="btn sm t" onClick={() => connectFrom(B.subKey(props.idx))}>Connect</button>
        </div>
      )}
      {fresh && linked && (
        <div class="status build-warn build-note">
          <b>{fresh} has no branch yet</b>
          <span>A transformer to another voltage at this station connects it.</span>
          <button class="btn sm t" onClick={() => { B.mode.value = 'connect'; B.ends.value = { a: fresh, b: fresh } }}>Connect</button>
        </div>
      )}
      <Seg small label="Add at this station" value={what} onChange={setWhat}
        options={[{ id: 'unit', label: 'Add unit' }, { id: 'load', label: 'Add load' }, { id: 'bus', label: 'Add bus' }]} />
      {what === 'unit' && <UnitForm idx={props.idx} />}
      {what === 'load' && <LoadForm idx={props.idx} />}
      {what === 'bus' && <BusForm idx={props.idx} onAdded={setAdded} />}
    </div>
  )
}

function connectFrom(key: string | null) {
  B.mode.value = 'connect'
  B.target.value = null
  B.ends.value = { a: key, b: null }
}

// ---- a new substation on empty map ---------------------------------------------------------------------------------
function NewSubstation(props: { lon: number; lat: number }) {
  const net = S.network.value!
  const tp = S.topo.value!
  const near = B.nearestSub(props.lon, props.lat)
  const ns = near ? tp.subs[near.idx] : null
  const nb = ns?.buses[0]
  const kvNear = ns ? Math.max(...ns.buses.map((b) => net.buses.kv[b])) : 345
  const dflt = B.KV_CLASSES.reduce((a, b) => (Math.abs(b - kvNear) < Math.abs(a - kvNear) ? b : a))
  const [name, setName] = useState<string | null>(null)
  const [kv, setKv] = useState<string | null>(null)
  const [num, setNum] = useState<string | null>(null)
  const [area, setArea] = useState<string | null>(null)
  const [zone, setZone] = useState<string | null>(null)
  const ref = useRef<HTMLInputElement>(null)
  const stem = B.nextName(net.buses.key?.map((k) => k.replace(/ \d+(\.\d+)?$/, '')), 'New substation')
  const k = value(kv ?? String(dflt))
  const busName = B.unique(net.buses.key, `${(name ?? stem).trim()} ${k != null && isFinite(k) ? F.kv(k).replace(' kV', '') : ''}`.trim())
  const number = num ?? String(B.freeBusNumber(net))
  const ar = area ?? String(nb != null ? net.buses.area[nb] : 1)
  const zn = zone ?? String(nb != null ? net.buses.zone[nb] : 1)
  const named = (rec: Record<string, string>, id: string, what: string) => rec[id] && rec[id] !== id ? `${rec[id]} (${what} ${id})` : `${what} ${id}`
  const submit = async () => {
    const n = value(number)
    const err = bad('Voltage', k, { above: 0 }) ?? bad('Bus number', n, { min: 1 })
    if (err) return err
    const r = await B.send({ op: 'add_bus', name: busName, number: n, kv: k, lon: round5(props.lon), lat: round5(props.lat),
      area: Number(ar), zone: Number(zn) })
    if (!r.ok) return r.error
    B.target.value = { kind: 'sub', bus: busName }
    return null
  }
  const areas = Object.keys(net.areas).length ? Object.keys(net.areas) : [ar]
  const zones = Object.keys(net.zones).length ? Object.keys(net.zones) : [zn]
  return (
    <div class="build-at build-new">
      <header class="build-at-h">
        <span class="insp-kind">New substation here</span>
        <span class="muted small">{F.num(Math.abs(props.lat), 3)}° {props.lat >= 0 ? 'N' : 'S'}, {F.num(Math.abs(props.lon), 3)}° {props.lon >= 0 ? 'E' : 'W'}</span>
      </header>
      <Form id={`new-${props.lon}-${props.lat}`} submit="Add substation" onSubmit={submit} focus={ref}
        note={<>Bus “{busName}”, number {number}, in {named(net.areas, ar, 'area')} and {named(net.zones, zn, 'zone')}
          {ns && near ? <>, as {ns.name} is{net.case.geo !== false ? `, ${F.num(near.km, near.km < 10 ? 1 : 0)} km away` : ' (the nearest station on this schematic map)'}</> : null}.
          Connect it to the grid next.</>}
        more={<>
          <Field label="Bus number" name="number" numeric value={number} onInput={setNum} />
          <Pick label="Area" name="area" value={ar} options={areas.map((a) => [a, named(net.areas, a, 'Area')])} onChange={setArea} />
          <Pick label="Zone" name="zone" value={zn} options={zones.map((z) => [z, named(net.zones, z, 'Zone')])} onChange={setZone} />
        </>}>
        <Field label="Name" name="name" wide value={name ?? stem} onInput={setName} inputRef={ref} />
        <Field label="Voltage" name="kv" unit="kV" numeric value={kv ?? String(dflt)} onInput={setKv} />
      </Form>
    </div>
  )
}

const round5 = (v: number) => Math.round(v * 1e5) / 1e5

// ---- Connect: a line or transformer between two stations ---------------------------------------------------------------
function ConnectForm(props: { a: number; b: number; fromKey: string | null; toKey: string | null }) {
  const net = S.network.value!
  const tp = S.topo.value!
  const sa = tp.subs[props.a], sb = tp.subs[props.b]
  const same = props.a === props.b
  const fromOpts = busOptions(net, sa.buses)
  const [from, setFrom] = useState<string | null>(null)
  const kvAt = (b: number) => net.buses.kv[b]
  const lineTo = (k: string) => sb.buses.find((b) => Math.abs(kvAt(b) - kvAt(busByKey(net, k))) < 0.5)
  const given = props.fromKey && fromOpts.some((o) => o[0] === props.fromKey) ? props.fromKey : fromOpts[0]?.[0]
  // Between two stations a line is the default: a clicked station's key is its top bus (B.subKey), which names the
  // station rather than a voltage, so a pair of equal voltages is tried first; a transformer only when none matches.
  const f0 = from ?? (same || props.fromKey !== B.subKey(props.a) ? given
    : [given, ...fromOpts.map((o) => o[0])].find((k) => lineTo(k) != null) ?? given)
  const fb = busByKey(net, f0)
  const toBuses = sb.buses.filter((b) => !same || b !== fb)
  const toOpts = busOptions(net, toBuses)
  const [to, setTo] = useState<string | null>(null)
  const sameKv = same ? undefined : lineTo(f0)
  const want = same ? toBuses.sort((x, y) => Math.abs(kvAt(x) - kvAt(fb)) - Math.abs(kvAt(y) - kvAt(fb)))[0] : toBuses[0]
  const prefer = props.toKey && props.toKey !== f0 && toOpts.some((o) => o[0] === props.toKey) ? props.toKey : null
  const t0 = to && toOpts.some((o) => o[0] === to) ? to
    : (sameKv != null ? net.buses.key?.[sameKv] : null) ?? prefer ?? (want != null ? net.buses.key?.[want] : toOpts[0]?.[0])
  const tb = t0 != null ? busByKey(net, t0) : -1
  const dist = same ? 0 : B.km(sa, sb)
  const [len, setLen] = useState<string | null>(null)
  const [rate, setRate] = useState<string | null>(null)
  const [r, setR] = useState<string | null>(null)
  const [x, setX] = useState<string | null>(null)
  const [bsh, setB] = useState<string | null>(null)
  const [name, setName] = useState<string | null>(null)
  const ref = useRef<HTMLInputElement>(null)
  if (!toOpts.length || tb < 0) {
    return <p class="hint build-one">{sa.name} has one bus: add a bus at another voltage there (Add, then Add bus), or click another station.</p>
  }
  // a schematic layout (a case without geography) has no distances: its length is the person's to give
  const geo = net.case.geo !== false
  const L0 = same ? '1.0' : geo ? F.num(Math.max(dist, 1), 1) : ''
  const L = value(len ?? L0)
  const d = B.branchDefaults(net, fb, tb, L != null && isFinite(L) ? L : 1)
  if (!d) return <p class="hint">This case offers no typical values for a new line.</p>
  const line = d.kind === 'line'
  const sized = !line || (L != null && isFinite(L)) // a line's r, x and b follow its length
  const auto = B.nextName(net.branches.key, line ? 'New line' : 'New transformer')
  const show = (s: string | null, v: number | null, dg: number, ok = true) => s ?? (v != null && ok ? F.num(v, dg).replace(/,/g, '') : '')
  const submit = async () => {
    const vals = { rate: value(show(rate, d.rate, 0)), r: value(show(r, d.r, 6, sized)), x: value(show(x, d.x, 6, sized)),
      b: value(show(bsh, d.b, 5, sized)) }
    const err = (line && vals.x == null && L == null ? `Length: ${geo ? 'a number' : 'this case\u2019s map is a schematic layout with no distances, so give the line\u2019s length in km (or its x under More)'}` : null)
      ?? (line && len != null && L != null ? bad('Length', L, { above: 0 }) : null)
      ?? (vals.rate == null ? `Rating: ${d.rate == null ? `no typical rating below ${F.kv(lowestKv(net))}: give one in MVA (0 for unrated)` : 'a number'}` : null)
      ?? bad('Rating', vals.rate, { min: 0 }) ?? bad('r', vals.r, { min: 0, empty: true }) ?? bad('x', vals.x) ?? bad('b', vals.b, { empty: true })
      ?? (vals.x === 0 ? 'x: not 0 (a branch needs a reactance)' : null)
    if (err) return err
    const res = await B.send({ op: 'add_branch', name: (name ?? auto).trim(), from: net.buses.id[fb], to: net.buses.id[tb], kind: d.kind,
      x: vals.x, r: vals.r ?? 0, ...(vals.b ? { b: vals.b } : {}), rate: vals.rate })
    if (!res.ok) return res.error
    B.ends.value = { a: null, b: null }
    return null
  }
  return (
    <Form id={`connect-${props.a}-${props.b}`} submit={line ? 'Add line' : 'Add transformer'} onSubmit={submit} focus={ref}
      note={<span class="bf-src">Typical {d.label}{!d.nearest ? '' : d.rate == null ? ` (below the table\u2019s lowest class: its conductor, and no typical rating)`
        : line ? ` (the nearest class in the table, its rating scaled to ${F.kv(d.kv[0])})` : ' (the nearest pair of classes in the table)'}
        {line ? <>: r {F.num(rowOf(net, d)?.r, 4)}, x {F.num(rowOf(net, d)?.x, 4)} Ω/km, b {F.num(rowOf(net, d)?.b, 2)} µS/km</> : null}. Source: {d.source}.</span>}
      more={<>
        <Field label="r" name="r" unit="pu" numeric value={show(r, d.r, 6, sized)} onInput={setR} title="Series resistance, per unit on the system base" />
        <Field label="x" name="x" unit="pu" numeric value={show(x, d.x, 6, sized)} onInput={setX} title="Series reactance, per unit on the system base (not 0)" />
        {line && <Field label="b" name="b" unit="pu" numeric value={show(bsh, d.b, 5, sized)} onInput={setB} title="Total charging susceptance, per unit" />}
        <Field label="Name" name="name" wide value={name ?? auto} onInput={setName} />
      </>}>
      <Pick label={`From · ${sa.name}`} name="from" wide value={f0} options={fromOpts} onChange={(v) => { setFrom(v); setTo(null) }} />
      <Pick label={`To · ${sb.name}`} name="to" wide value={t0!} options={toOpts} onChange={setTo} />
      <p class="bf-kind" data-kind={d.kind}><b>{line ? `Line, ${F.kv(d.kv[0])}` : `Transformer, ${F.kv(Math.max(...d.kv)).replace(' kV', '')}/${F.kv(Math.min(...d.kv))}`}</b></p>
      {line && <Field label="Length" name="km" unit="km" numeric value={len ?? L0} onInput={setLen} inputRef={ref}
        placeholder={geo ? undefined : 'required'}
        title={same ? 'Two buses at one station: a short tie' : geo ? `${F.num(dist, 1)} km straight between the stations; a route is longer`
          : 'This case\u2019s map is a schematic layout with no distances: give the line\u2019s length'} />}
      <Field label="Rating" name="rate" unit="MVA" numeric value={show(rate, d.rate, 0)} onInput={setRate} inputRef={line ? undefined : ref}
        placeholder={d.rate == null ? 'required' : undefined} />
    </Form>
  )
}

const rowOf = (net: Network, d: B.BranchDefaults) => B.lineType(net, d.kv[0])?.row
const lowestKv = (net: Network) => Math.min(...(net.typical?.lines ?? []).map((r) => r.kv))

function Connect() {
  const tp = S.topo.value!
  const e = B.ends.value
  const a = B.subOf(e.a), b = B.subOf(e.b)
  return (
    <div class="build-at build-connect">
      <ol class="build-steps">
        <li class={a >= 0 ? 'done' : 'now'}><span>From</span><b>{a >= 0 ? tp.subs[a].name : 'click a station'}</b></li>
        <li class={b >= 0 ? 'done' : a >= 0 ? 'now' : ''}><span>To</span><b>{b >= 0 ? tp.subs[b].name : a >= 0 ? 'click the other end (or the same station for a transformer)' : '—'}</b></li>
      </ol>
      {a >= 0 && b >= 0 && <ConnectForm key={`${a}-${b}`} a={a} b={b} fromKey={e.a} toKey={e.b} />}
      {a >= 0 && <button class="link" onClick={() => (B.ends.value = { a: null, b: null })}>Start again</button>}
    </div>
  )
}

// ---- what the last change did ------------------------------------------------------------------------------------
function OutcomeLine(props: { o: B.Outcome }) {
  const o = props.o
  const parts: string[] = []
  const [l0, l1] = o.price ?? [null, null]
  // no price after the change is news (an infeasible dispatch, or a solve that failed); none before it, a footnote
  const lostPrice = l1?.lmp === null ? l1 : null
  if (l0?.lmp != null && l1?.lmp != null) parts.push(`load-weighted LMP ${F.usd(l0.lmp)} → ${F.usd(l1.lmp)}`)
  else if (l1?.lmp != null) parts.push(`load-weighted LMP ${F.usd(l1.lmp)} (${l0?.lmp === null && l0.infeasible ? 'no feasible dispatch' : 'none'} before)`)
  if (lostPrice) parts.push(lostPrice.infeasible ? 'no feasible dispatch after the change' : `the DC-OPF failed after the change (${lostPrice.error})`)
  if (o.before && o.after && o.before.max_loading != null && o.after.max_loading != null) {
    parts.push(`max loading ${F.pct(o.before.max_loading, 0)} → ${F.pct(o.after.max_loading, 0)}`)
  }
  // overloads compared branch by branch: two relieved and two new are not "as before"
  const ov = o.overloads
  if (ov && o.before && o.after) {
    const moved = [...(ov.added.length ? [`${ov.added.length} new overload${ov.added.length === 1 ? '' : 's'}`] : []),
      ...(ov.relieved.length ? [`${ov.relieved.length} relieved`] : [])]
    parts.push(moved.length ? moved.join(', ') : ov.after ? `${ov.after} overload${ov.after === 1 ? '' : 's'}, as before` : 'no overloads')
  }
  if (o.diverged) parts.push('AC did not converge: the map keeps the last solution')
  const isl = o.islanded
  const islSub = isl ? B.islandedSub(isl) : null
  const worse = !!ov?.added.length
  return (
    <div class={`status ${isl || o.diverged || worse || lostPrice ? 'build-warn' : 'ok'} build-out`} role="status" data-islanded={isl ? isl.buses.length : 0}
      title={lostPrice?.infeasible ? lostPrice.error : undefined}>
      <b>{o.label}</b>
      {parts.length > 0 && <span class="build-delta">{parts.join(' · ')}</span>}
      {isl && (
        <span class="build-isl"><Icon.contingency size={13} /> It {B.islandText(isl)}
          {islSub && <> · <button class="link" onClick={() => connectFrom(islSub)}>Connect it back</button></>}</span>
      )}
    </div>
  )
}

// ---- the panel -----------------------------------------------------------------------------------------------------
function BuildPanel() {
  const net = S.network.value
  const tp = S.topo.value
  const [all, setAll] = useState<'built' | 'all'>('built')
  if (!net || !tp) return null
  const m = B.mode.value
  const t = B.target.value
  const sub = t?.kind === 'sub' ? B.subOf(t.bus) : -1
  const edits = S.activeEdits.value
  const built = edits.filter((x) => structural(x.entry)).length
  const o = B.outcome.value
  const shown = o && o.version === S.history.value.version ? o : null
  const idle = m === 'add' && sub < 0 && t?.kind !== 'map'
  return (
    <div class="panel-body build">
      <Section title="Build" aside={<Seg small label="Build mode" value={m} onChange={(v) => { B.mode.value = v; B.ends.value = { a: null, b: null }; B.target.value = null }}
        options={[{ id: 'add', label: 'Add', title: 'Click a station, or empty map' }, { id: 'connect', label: 'Connect', title: 'Click two stations: a line or a transformer' }]} />}>
        <p class="hint"><Icon.target size={14} />{m === 'add'
          ? 'Click a station to add a unit, a load or a bus there; click empty map for a new substation. Remove anything from its inspector.'
          : 'Click the station at one end, then the other: a line between equal voltages, a transformer between two. Esc cancels.'}</p>
        {shown && <OutcomeLine o={shown} />}
        {m === 'add' && sub >= 0 && <AtStation key={t?.kind === 'sub' ? t.bus : ''} idx={sub} />}
        {m === 'add' && t?.kind === 'map' && <NewSubstation key={`${t.lon},${t.lat}`} lon={t.lon} lat={t.lat} />}
        {m === 'connect' && <Connect />}
        {idle && built === 0 && (
          <EmptyState action={{ label: 'Connect', onClick: () => connectFrom(null) }}>Nothing built yet. Click a station to add a unit or
            load, click the map to add a substation, or press Connect to draw a line.</EmptyState>
        )}
        <div class="row">
          <span class="row-l">Lines show</span>
          <Seg small value={S.colorMode.value === 'delta' ? 'delta' : 'loading'} onChange={(v) => (S.colorMode.value = v)}
            options={[{ id: 'loading', label: 'Loading' }, { id: 'delta', label: 'Δ since last edit' }]} />
        </div>
        <label class="check build-price" title="The DC-OPF's bus LMPs weighted by load: unlike λ, the reference bus's price, it means the same before and after an edit that moves the reference">
          <input type="checkbox" checked={B.priceWanted()} onChange={(e) => (B.priceOn.value = (e.target as HTMLInputElement).checked)} />
          <span>Load-weighted LMP before and after each change<small class="muted">a DC-OPF on each side{(net.case.buses ?? 0) >= 5000 ? '; off by default on a case this size (several seconds each)' : ''}</small></span>
        </label>
      </Section>
      {edits.length > 0 && (
        <Section title={`Your changes · ${built}`} aside={<Seg small label="Show" value={all} onChange={setAll}
          options={[{ id: 'built', label: 'Built' }, { id: 'all', label: `All edits · ${edits.length}` }]} />}>
          <div class="build-changes">
            <EditItems only={all === 'built' ? structural : undefined}
              empty={<p class="muted small">Nothing added or removed yet: the other edits are under All edits.</p>} />
            <div class="edits-f build-f"><EditActions /></div>
          </div>
        </Section>
      )}
    </div>
  )
}

// While Build is open: Connect's ends on the map (the first an anchor, the second picked, a dashed link between them), the
// point a new substation would go, and nothing once another tool takes over. The panel starts afresh on another case.
let session = ''
effect(() => {
  const net = S.network.value
  if (net && net.session !== session) {
    session = net.session
    B.reset()
  }
  const tp = S.topo.value
  const live = S.activeTool.value === 'build'
  const e = B.ends.value
  const t = B.target.value
  const m = B.mode.value
  if (!live || !tp) {
    if (S.overlay.peek()?.tool === 'build') S.overlay.value = null
    return
  }
  const points: S.OverlayPoint[] = []
  const links: [number, number][][] = []
  if (m === 'connect') {
    const a = B.subOf(e.a), b = B.subOf(e.b)
    if (a >= 0) points.push({ lon: tp.subs[a].lon, lat: tp.subs[a].lat, role: 'anchor', n: tp.subs[a].name })
    if (b >= 0) points.push({ lon: tp.subs[b].lon, lat: tp.subs[b].lat, role: 'sel', n: a === b ? undefined : tp.subs[b].name })
    if (a >= 0 && b >= 0 && a !== b) links.push([[tp.subs[a].lon, tp.subs[a].lat], [tp.subs[b].lon, tp.subs[b].lat]])
  } else if (t?.kind === 'map') {
    points.push({ lon: t.lon, lat: t.lat, role: 'pin', n: 'new substation' })
  }
  S.overlay.value = points.length ? { tool: 'build', points, links } : null
})

registerTool({
  id: 'build', title: 'Build', key: 'z', order: 25, icon: Icon.build, Panel: BuildPanel, needs: 'physical cases',
  status: () => {
    const o = B.outcome.value
    if (o?.islanded && o.version === S.history.value.version) return { label: B.islandText(o.islanded).replace(/, .*/, ''), tone: 'warn' }
    const n = S.activeEdits.value.filter((x) => structural(x.entry)).length
    return n ? { label: `${n} change${n === 1 ? '' : 's'}`, tone: 'ok' } : { label: 'nothing built', tone: 'idle' }
  },
  keys: [['Esc', 'Cancel the pick or the form']],
  onKey: (e) => {
    if (e.key !== 'Escape') return false
    const en = B.ends.value
    if (en.b) { B.ends.value = { a: en.a, b: null }; return true }
    if (en.a) { B.ends.value = { a: null, b: null }; return true }
    if (B.target.value) { B.target.value = null; return true }
    return false
  },
  onMapClick: (kind, id, at) => {
    if (kind === 'branch') return false // selected as usual: its inspector removes it
    if (B.mode.value === 'connect') {
      if (kind !== 'sub') return true
      const key = B.subKey(id)
      const en = B.ends.value
      B.ends.value = !en.a || en.b ? { a: key, b: null } : { a: en.a, b: key }
      return true
    }
    if (kind === 'sub') {
      B.target.value = { kind: 'sub', bus: B.subKey(id)! }
      S.selection.value = { kind: 'sub', id }
      S.inspectorOpen.value = true
      return true
    }
    S.selection.value = null
    B.target.value = { kind: 'map', lon: at.lon, lat: at.lat }
    return true
  },
})
