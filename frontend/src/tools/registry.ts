// Frontend tool plug-ins. A tool contributes a rail button, a panel, and optionally a map-click
// handler; tools/index.ts imports the built-ins and a UI extension its own (docs/extending.md). Mirror of
// packages/server/src/chatlmp/tools. Ids and keys are claimed (ext/host.ts): two tools with one id or one key stop the app.
import type { ComponentType } from 'preact'
import type { Network } from '../api'
import { claim } from '../ext/host'
import { activeTool, network, panelOpen } from '../store'

export interface ToolDef {
  id: string
  title: string
  key: string // keyboard shortcut (single character)
  order: number
  icon: (p: any) => any
  Panel: ComponentType
  // Return true if the tool consumed the click; `at` is where on the map it landed.
  onMapClick?: (kind: 'branch' | 'sub' | 'none', id: number, at: { lon: number; lat: number; x: number; y: number }) => boolean
  // Keys the tool handles while active, before the global ones; return true if consumed. `keys` lists them for the keymap.
  onKey?: (e: KeyboardEvent) => boolean
  keys?: [string, string][]
  onActivate?: () => void
  // Case kinds the tool works on (`network.case.kind`; default: grid cases only; '*': every kind)
  kinds?: string[]
  // Whether the open network offers the tool (default: always), and where it applies, for the keyboard map (it dims
  // a tool the open case does not offer and names what it needs: "physical cases", "imported models that …")
  available?: (net: Network) => boolean
  needs: string
  // A legend block shown while the tool is active (ui/App.tsx Legend), in place of the OPF's LMP block
  Legend?: ComponentType
  // The status chip in the panel header: what the tool shows for the open network ("not run", "running 40%", "certified")
  status?: () => ToolStatus
}

export interface ToolStatus { label: string; tone: 'ok' | 'warn' | 'hot' | 'busy' | 'idle' }
export const NOT_RUN: ToolStatus = { label: 'not run', tone: 'idle' }

const registry = new Map<string, ToolDef>()

export function registerTool(t: ToolDef) {
  claim('tool', t.id)
  claim('shortcut', t.key)
  registry.set(t.id, t)
}

/** Whether tool `t` works on a case of `kind`. */
export const servesKind = (t: ToolDef, kind: string) => (t.kinds ?? ['grid']).some((k) => k === '*' || k === kind)

export function allTools(): ToolDef[] {
  const net = network.value
  const kind = net?.case.kind ?? 'grid'
  return [...registry.values()].filter((t) => servesKind(t, kind) && (!net || !t.available || t.available(net)))
    .sort((a, b) => a.order - b.order)
}

// Every registered tool, whatever the open case supports (the keyboard map lists them all).
export function everyTool(): ToolDef[] {
  return [...registry.values()].sort((a, b) => a.order - b.order)
}

export function getTool(id: string): ToolDef | undefined {
  return registry.get(id)
}

/** The tool that takes keys and map clicks: the active one, only while its panel is open and the open case offers it.
 * A collapsed panel, or a tool left active from another case (a plug-in's tool after switching to a case that lacks
 * it), takes none: its keys double as the studio's own (Enter re-solves, where such a tool gives it its own meaning). */
export function liveTool(): ToolDef | undefined {
  if (!panelOpen.value) return undefined
  const t = registry.get(activeTool.value)
  return t && allTools().includes(t) ? t : undefined
}
