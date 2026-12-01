// The Build tool's half in the inspectors (docs/flexibility.md, "The Build tool"), registered through
// ui/inspector-registry.ts: Remove on a branch; on a substation, Add here (the Build tool at that station) and Remove
// bus…, which lists the station's buses by voltage with what goes with each (its branches, units and load). A unit's and
// a load's Remove sit beside their Trip in ui/inspector-edits.tsx. Each removal is one `remove` op, sent as the Build
// tool sends its own (tools/build-api.ts): applied, solved, in the edit list, undone with ⌘Z, and an island it leaves is
// said out loud.
import { signal } from '@preact/signals'
import * as F from '../format'
import * as S from '../store'
import * as B from '../tools/build-api'
import { type InspectorProps, registerInspectorAction, registerInspectorSection } from './inspector-registry'
import '../styles/build.css'

// the station whose Remove bus… list is open, by a bus key (a removal moves the stations' numbers)
const listFor = signal<string | null>(null)

export async function remove(op: Record<string, unknown>) {
  const r = await B.send(op)
  if (!r.ok) S.toast(`Remove failed: ${r.error}`, 'error', 7000)
}

const UNDO = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘Z' : 'Ctrl+Z'

function RemoveBranch(props: InspectorProps) {
  return (
    <button class="btn danger" data-act="remove-branch" disabled={S.editing.value > 0}
      title={`Take the branch out of the network (remove): ${UNDO} or the edit list puts it back`}
      onClick={() => void remove({ op: 'remove', branch: props.id })}>Remove</button>
  )
}

function AddHere(props: InspectorProps) {
  const key = B.subKey(props.id)
  const t = B.target.value
  if (S.activeTool.value === 'build' && S.panelOpen.value && B.mode.value === 'add' && t?.kind === 'sub' && B.subOf(t.bus) === props.id) return null
  return (
    <button class="btn" data-act="add-here" title="Add a unit, a load or a bus at this station (the Build tool, Z)"
      onClick={() => {
        S.activeTool.value = 'build'
        S.panelOpen.value = true
        if (S.colorMode.value === 'price' || S.colorMode.value === 'ptdf') S.colorMode.value = 'loading' // the other tool's colouring
        B.mode.value = 'add'
        if (key) B.target.value = { kind: 'sub', bus: key }
      }}>Add here</button>
  )
}

function RemoveBusToggle(props: InspectorProps) {
  const key = B.subKey(props.id)
  const open = !!key && listFor.value === key
  return (
    <button class="btn danger" data-act="remove-bus" aria-expanded={open} title="Remove one of this station's buses, with what is connected to it"
      onClick={() => (listFor.value = open ? null : key)}>Remove bus…</button>
  )
}

/** What goes with bus `b`: its branches, its units (and their MW) and its load. */
export function cascade(b: number) {
  const net = S.network.value!
  const branches = net.branches.f.reduce((n, f, k) => n + (f === b || net.branches.t[k] === b ? 1 : 0), 0)
  const units = net.gens.bus.flatMap((x, g) => (x === b ? [g] : []))
  const mw = units.reduce((s, g) => s + (S.wstate.value?.pmax[g] ?? net.gens.pmax[g]), 0)
  return { branches, units: units.length, mw, load: net.buses.pd[b] }
}

export function cascadeText(c: ReturnType<typeof cascade>): string {
  const parts = [`${c.branches} branch${c.branches === 1 ? '' : 'es'}`]
  if (c.units) parts.push(`${c.units} unit${c.units === 1 ? '' : 's'} (${F.mw(c.mw)} MW)`)
  if (c.load) parts.push(`${F.mw(c.load)} MW load`)
  return parts.join(', ')
}

function RemoveBusList(props: InspectorProps) {
  const net = S.network.value
  const sub = S.topo.value?.subs[props.id]
  const key = B.subKey(props.id)
  if (!net || !sub || !key || listFor.value !== key) return null
  const buses = [...sub.buses].sort((a, b) => net.buses.kv[b] - net.buses.kv[a])
  return (
    <section class="rm-buses" aria-label="Remove a bus">
      <h3>Remove a bus and what is connected to it</h3>
      {buses.map((b) => (
        <div class="rm-bus" data-bus={net.buses.id[b]}>
          <span>{F.kv(net.buses.kv[b])} · {net.buses.name[b]} <small>#{net.buses.id[b]} · {cascadeText(cascade(b))}</small></span>
          <button class="btn sm danger" disabled={S.editing.value > 0} title={`Remove bus ${net.buses.id[b]} (${UNDO} puts it all back)`}
            onClick={() => { if (sub.buses.length === 1) listFor.value = null; void remove({ op: 'remove', bus: net.buses.id[b] }) }}>Remove</button>
        </div>
      ))}
    </section>
  )
}

registerInspectorAction({ kind: 'branch', order: 20, Component: RemoveBranch, id: 'build-remove-branch' })
registerInspectorAction({ kind: 'sub', order: 20, Component: AddHere, id: 'build-add-here' })
registerInspectorAction({ kind: 'sub', order: 30, Component: RemoveBusToggle, id: 'build-remove-bus' })
registerInspectorSection({ kind: 'sub', order: 90, block: true, Component: RemoveBusList, id: 'build-remove-bus-list' })
