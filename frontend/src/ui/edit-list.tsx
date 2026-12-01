// The edit list (docs/guide/tools/network-view.md, "The edit list"): every active edit in order with a person's label,
// each removable on its own (the later edits are applied again without it; Put back returns it), Copy as CLI and Copy
// as MCP to put the command and the tool call that run the same scenario on the clipboard, and Save as snapshot to reopen
// it later. Each row reads as a person would say it (a label and a plain kind word): op names and keys stay off screen.
//
// It is a drawer under the top bar's Edits button, beside the inspector: one click from any tool, and it never takes the
// tool panel's place, so an open OPF, Transfer or N-1 panel stays in view and follows each edit as it comes and goes (on
// a window too narrow for both, styles/edits.css lays it over the inspector instead). While an edit request is in flight
// its × and Put back wait: the list they would change is the one that reply replaces. The Build tool (tools/build.tsx)
// shows the same list, its added and removed elements first, with the same actions (`EditItems`, `EditActions`).
import type { ComponentChildren } from 'preact'
import { useRef, useState } from 'preact/hooks'
import type { HandOff, HistoryEntry } from '../api'
import * as A from '../actions'
import * as S from '../store'
import { flyToBranches, flyToSub } from '../map/map'
import { Icon } from './icons'
import { EmptyState } from './widgets'
import '../styles/edits.css'

export function EditsButton() {
  if (!S.editable.value) return null
  const n = S.activeEdits.value.length
  const open = S.editsOpen.value
  return (
    <button class={`icon-btn edits-btn ${open ? 'on' : ''}`} aria-label="Edits" aria-expanded={open} aria-controls="edits-pop"
      title={`Edits: everything you changed, ${n} active`} onClick={() => (S.editsOpen.value = !open)}>
      <Icon.edits size={18} />{n > 0 && <span class="edits-n">{n}</span>}
    </button>
  )
}

/** Select the element an edit acts on and fly to it. */
function show(e: HistoryEntry) {
  const t = e.target
  const net = S.network.value
  const tp = S.topo.value
  if (!t || t.row < 0 || !net || !tp) return
  if (t.kind === 'branch') {
    S.selection.value = { kind: 'branch', id: t.row }
    flyToBranches([t.row])
    return
  }
  const bus = t.kind === 'gen' ? net.gens.bus[t.row] : t.kind === 'load' ? net.loads?.bus[t.row] : t.row
  if (bus == null) return
  const sub = tp.busSub[bus]
  S.selection.value = { kind: 'sub', id: sub }
  flyToSub(sub)
}

const KIND: Record<string, string> = { branch: 'branch', gen: 'unit', load: 'load', bus: 'bus' }

// What a `set` changed, in a person's words, by its first attribute (ours or the PyPSA name it stands for)
const SET_WORD: Record<string, string> = {
  rate: 'rating', rate_b: 'rating', rate_c: 'rating', s_nom: 'rating', r: 'impedance', x: 'impedance', b: 'impedance', tap: 'tap',
  tap_ratio: 'tap', shift: 'phase shift', phase_shift: 'phase shift', pmax: 'capacity', p_nom: 'capacity', pmin: 'minimum output',
  p_min_pu: 'minimum output', p: 'dispatch', p_set: 'dispatch', v: 'voltage', cost: 'cost', marginal_cost: 'cost', c2: 'cost', c0: 'cost',
  qmax: 'reactive limit', qmin: 'reactive limit', fuel: 'fuel', carrier: 'fuel', pd: 'load', qd: 'load',
}
const OP_WORD: Record<string, string> = {
  gen_p: 'dispatch', gen_v: 'voltage', load_scale: 'load', transfer: 'transfer', renewables: 'wind and solar', cost_model: 'costs',
  restore_branches: 'back in service', reset: 'reset', remove: 'removed', add_gen: 'new unit', add_load: 'new load', add_bus: 'new bus',
}

/** One plain word for what an edit does ("rating", "outage", "new unit"): the list's subtitle, never the op's name. */
export function kindWord(e: HistoryEntry): string {
  const op = String(e.op.op)
  const on = e.op.on ?? e.op.active
  // a status op without `on` toggles: its label says which way it went
  const up = on != null ? !!on : /^(Close|Start)\b/.test(e.label)
  if (op === 'branch_status') return up ? 'back in service' : 'outage'
  if (op === 'gen_status') return up ? 'start' : 'trip'
  if (op === 'add_branch') return e.op.kind === 'transformer' ? 'new transformer' : 'new line'
  if (op === 'set') {
    // taking an element out (or back) says more than any value set with it, a load's included
    if (on != null) return e.target?.kind === 'gen' ? (up ? 'start' : 'trip') : up ? 'back in service' : 'outage'
    if (e.target?.kind === 'load') return 'load'
    const attrs = Object.keys(e.op).filter((k) => !['op', 'branch', 'gen', 'load', 'bus'].includes(k))
    return attrs.map((k) => SET_WORD[k]).find(Boolean) ?? 'change'
  }
  return OP_WORD[op] ?? 'change'
}

/** The edits that add or remove an element (the Build tool's "Your changes"). */
export const structural = (e: HistoryEntry) => { const op = String(e.op.op); return op.startsWith('add_') || op === 'remove' }

/** The active edits in order, each removable on its own (the later ones are applied again without it), and Put back for
 * the one last taken off. `only` keeps the edits it picks, each with its number in the whole list (the Build tool lists
 * the elements added and removed); `empty` is what shows when none is left. */
export function EditItems(props: { only?: (e: HistoryEntry) => boolean; empty: ComponentChildren }) {
  const all = S.activeEdits.value.map((x, n) => ({ ...x, n }))
  const list = props.only ? all.filter((x) => props.only!(x.entry)) : all
  const removed = S.removedEdit.value
  const busy = S.editing.value > 0
  return (
    <>
      {!list.length && !removed && props.empty}
      {list.length > 0 && (
        <ol class="list edits-list">
          {list.map(({ i, n, entry: e }) => (
            <li class={`item edit-item ${structural(e) ? 'edit-structural' : ''}`} data-i={i} data-op={String(e.op.op)}>
              <span class="edit-n">{n + 1}</span>
              <button class="item-main" disabled={!e.target || e.target.row < 0}
                title={e.target ? `Select this ${KIND[e.target.kind]} on the map (${e.target.key})` : e.label} onClick={() => show(e)}>
                <span class="item-t edit-t">{S.entryLabel(e)}</span>
                <span class="item-s">{kindWord(e)}</span>
              </button>
              <button class="icon-btn sm edit-x" aria-label={`Remove edit ${n + 1}`} disabled={busy}
                title={busy ? 'Waiting for the edit on its way to the server' : 'Remove this edit: the later ones are applied again without it'}
                onClick={() => A.removeEdit(i)}><Icon.close size={14} /></button>
            </li>
          ))}
        </ol>
      )}
      {removed && (
        <div class="status edits-removed">
          <span>Removed: {removed.label}</span>
          <button class="link" disabled={busy} onClick={() => A.putBackEdit()}>Put back</button>
        </div>
      )}
    </>
  )
}

/** Copy as CLI, Copy as MCP and Save as snapshot: the command, the tool call and the snapshot of the session's edits.
 * The two copies go straight to the clipboard with a toast, nothing on screen: each asks the server at the click, so it
 * is always the scenario the list shows now, never one from before an undo or a removed edit. */
export function EditActions() {
  const n = S.activeEdits.value.length
  const h = S.history.value
  const [saving, setSaving] = useState(false)
  const [label, setLabel] = useState('')
  const [saved, setSaved] = useState<{ r: HandOff; typed: string } | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const none = !n && !h.logged
  const copy = async (form: 'cli' | 'mcp') => {
    const got = await A.copyReproduce(form)
    // the Lab's approximations are the session's own: the copy runs without them, so say so (the names stay off screen),
    // once it is on the clipboard
    const k = got?.copied ? got.r.notes.length : 0
    if (k) S.toast(`It runs with the default settings: ${k} Lab setting${k === 1 ? '' : 's'} of this session ${k === 1 ? 'is' : 'are'} not carried`, 'warn', 8000)
  }
  const save = async () => {
    const typed = label.trim()
    const r = await A.saveSnapshot(typed || `${n} edit${n === 1 ? '' : 's'}`)
    if (r) { setSaved({ r, typed }); setSaving(false); setLabel('') }
  }
  return (
    <>
      <div class="edits-actions">
        <button class="btn sm" disabled={none} title="Copy the command that runs this scenario: the OPF (or its security-constrained mode, with its options) while the map shows its prices, else the power flow in the current mode"
          onClick={() => copy('cli')}>Copy as CLI</button>
        <button class="btn sm" disabled={none} title="Copy the matching MCP tool call (name and arguments)" onClick={() => copy('mcp')}>Copy as MCP</button>
        <button class="btn sm" disabled={none} aria-expanded={saving} title="Keep this scenario: reopen it later from the Runs page (R) or its link"
          onClick={() => { setSaving(!saving); setSaved(null); requestAnimationFrame(() => input.current?.focus()) }}>Save as snapshot</button>
      </div>
      {saving && (
        <form class="edits-save" onSubmit={(e) => { e.preventDefault(); void save() }}>
          <input ref={input} class="num-in" aria-label="Snapshot label" placeholder="Label (optional)" value={label}
            onInput={(e) => setLabel((e.target as HTMLInputElement).value)} />
          <button class="btn sm primary" type="submit">Save</button>
        </form>
      )}
      {saved && (
        <div class="status ok edits-saved">
          <b title={`Snapshot ${saved.r.snapshot}`}>Saved as a snapshot{saved.r.label ? ` · ${saved.r.label}` : ''}: open it from Runs</b>
          {saved.typed && saved.r.label !== saved.typed && (
            <span class="edits-relabel">This scenario was saved before as “{saved.r.label}”: a snapshot is its case and edits, so it keeps
              that label, not “{saved.typed}”.</span>
          )}
          <button class="link" onClick={() => A.copy(saved.r.ui, 'Snapshot link')}>Copy link</button>
        </div>
      )}
    </>
  )
}

function Drawer() {
  const list = S.activeEdits.value
  const h = S.history.value
  const before = h.undo.length - list.length // edits a reset put out of play
  return (
    <aside class="edits-pop" id="edits-pop" aria-label="Edits">
      <header class="panel-h">
        <div class="panel-t"><h2>Edits</h2><span class="panel-case">{list.length} active · in order</span></div>
        <button class="icon-btn sm" aria-label="Close edits" title="Close" onClick={() => (S.editsOpen.value = false)}><Icon.close size={16} /></button>
      </header>
      <div class="edits-body">
        <EditItems empty={<EmptyState>No edits yet. Click a line or a substation on the map and change it: take it out, derate it, trip or
          derate a unit, set a load; or add and remove elements with the Build tool (Z).</EmptyState>} />
        {(before > 0 || !!h.logged) && (
          <p class="muted small">{before > 0 ? `${before} earlier edit${before === 1 ? ' was' : 's were'} cleared by a reset. ` : ''}
            {h.logged ? `${h.logged} older edit${h.logged === 1 ? '' : 's'} beyond the undo history's 200 apply too: they are not listed and stay as they are.` : ''}</p>
        )}
      </div>
      <footer class="edits-f"><EditActions /></footer>
    </aside>
  )
}

export function EditsDrawer() {
  if (!S.editsOpen.value || !S.editable.value) return null
  return <Drawer />
}
