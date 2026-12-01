// Inspector extension points, mirroring tools/registry.ts: a module adds rows to the Branch and Substation inspectors
// and buttons to their action rows by registering them, without editing ui/App.tsx (docs/extending.md).
//
//   registerInspectorSection({ kind: 'branch', order: 50, Component })   rows at the end of the inspector's details:
//       `dt`/`dd` pairs (they sit in a two-column `dl.kv`)
//   registerInspectorSection({ kind: 'sub', order: 50, block: true, Component })   a block of its own after the details
//       (an editor, a list, a card: any markup; ui/inspector-edits.tsx registers the inspectors' editors this way)
//   registerInspectorSection({ kind: 'branch', order: 50, head: true, Component })   a block of its own right under
//       the headline numbers, before the details (a card: where a model's parameters come from, say)
//   registerInspectorAction({ kind: 'sub', order: 50, Component })      buttons at the end of the action row
//
// Every part has an `id`, claimed like a tool's (ext/host.ts): two parts with one id stop the app at start-up. A part
// shows wherever it renders something; return null where it does not apply (a part for one kind of case).
// Each Component gets the selected element: a branch's row index, or a substation's index in S.topo.subs. Read the
// rest from store.ts signals; edits go through actions.ts (`edit`, or `applyEdit` for a payload already fetched).
import type { ComponentType } from 'preact'
import { claim } from '../ext/host'

export type InspectorKind = 'branch' | 'sub'
export interface InspectorProps { kind: InspectorKind; id: number }
export interface InspectorPart {
  kind: InspectorKind
  order: number // lower renders first; the built-in rows and buttons always come first
  block?: boolean // a section that renders its own block after the details, not `dt`/`dd` rows inside them
  head?: boolean // a block right under the headline numbers, before the details (sections only)
  Component: ComponentType<InspectorProps>
  id: string // re-registering the same id after start-up (a module reloaded in development) replaces the earlier part
}

const sections: InspectorPart[] = []
const actions: InspectorPart[] = []

function add(list: InspectorPart[], p: InspectorPart, registry: string) {
  claim(registry, p.id)
  const i = list.findIndex((x) => x.id === p.id)
  if (i >= 0) list[i] = p
  else list.push(p)
  list.sort((a, b) => a.order - b.order)
}

export function registerInspectorSection(p: InspectorPart) {
  add(sections, p, 'inspector section')
}

export function registerInspectorAction(p: InspectorPart) {
  add(actions, p, 'inspector action')
}

export function inspectorSections(kind: InspectorKind, block = false, head = false): InspectorPart[] {
  return sections.filter((p) => p.kind === kind && !!p.block === block && !!p.head === head)
}

export function inspectorActions(kind: InspectorKind): InspectorPart[] {
  return actions.filter((p) => p.kind === kind)
}
