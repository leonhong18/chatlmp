// The shell's extension points beyond views and tools (pages/registry.ts, tools/registry.ts) and the inspector parts
// (ui/inspector-registry.ts): what a module registers to change how a kind of case, a colouring or the map behaves,
// without editing ui/App.tsx, store.ts, actions.ts or map/map.ts (docs/extending.md, "UI extensions"). Each item has an
// `id`, claimed in ext/host.ts (two owners of one id stop the app at start-up), and most an `order` (lower first).
//
// The registries are plain lists, read when the shell renders or a signal they read changes; register at import time.
import type { ComponentChildren, ComponentType } from 'preact'
import type { Network } from '../api'
import type { TsOptions } from '../tools/timeseries-api'
import { claim } from './host'

export interface Ordered { id: string; order?: number }

/** A keyed, ordered list: `add` claims the id, so the same id twice during loading is an error (host.ts). */
export class Registry<T extends Ordered> {
  private items: T[] = []
  constructor(readonly name: string) {}

  add(p: T) {
    claim(this.name, p.id)
    const i = this.items.findIndex((x) => x.id === p.id)
    if (i >= 0) this.items[i] = p
    else this.items.push(p)
    // a stable sort: equal orders keep their registration order
    this.items.sort((a, b) => (a.order ?? 50) - (b.order ?? 50))
  }

  all(): readonly T[] {
    return this.items
  }

  get(id: string): T | undefined {
    return this.items.find((x) => x.id === id)
  }
}

// ---- kinds of case -----------------------------------------------------------------------------------------------
/** How the studio treats one `network.case.kind` other than 'grid' (the default, which needs no entry): which tool it
 * opens on, what replaces the top bar's summary, the legend, the tooltip and the inspectors, and its contour cycle. */
export interface CaseKind {
  id: string // the case kind, as the network payload's `case.kind` names it
  defaultTool: string // the tool such a case opens on (and falls back to when the active one is not offered)
  /** On opening such a case: the tool to switch to from `active`, or null to keep it. */
  toolOnOpen?: (active: string) => string | null
  editable?: boolean // false: no edit list, no hand-off to an agent (default true)
  priceBase?: boolean // the bus price colouring is this kind's base view: leaving the OPF tool keeps it
  contours?: string[] // the V key's contour cycle (default: none, voltage, angle, lmp)
  branchName?: (net: Network, k: number) => string
  Summary?: ComponentType
  /** The legend's content in place of the grid's (its `lg-block`s): the shell puts it in the legend's frame, the one
   * landmark every legend sits in (ui/legend-frame.tsx), so it renders no `.legend` container of its own. */
  Legend?: ComponentType
  /** The hover tooltip's body for a branch or a station (read signals freely); null falls back to the grid's. */
  tooltip?: (kind: 'branch' | 'sub', id: number) => ComponentChildren | null
  BranchInspector?: ComponentType<{ k: number }>
  SubInspector?: ComponentType<{ idx: number }>
}
export const caseKinds = new Registry<CaseKind>('case kind')
export const registerCaseKind = (k: CaseKind) => caseKinds.add(k)
export const caseKindOf = (net: Network | null | undefined): CaseKind | undefined => (net ? caseKinds.get(net.case.kind ?? 'grid') : undefined)

// ---- the line colouring and the contour --------------------------------------------------------------------------
/** The colours the map draws with (themes/themes.ts): the grid palette `g` and the mode `m`. */
export interface MapPalette { g: Record<string, any>; m: Record<string, any> }

/** A line colouring beyond the core's (loading, kV class, Δ flow, PTDF, price). */
export interface ColorMode extends Ordered {
  applies?: (net: Network) => boolean // whether the open case offers it (default: always)
  option?: { label: string; title?: string } // a choice in the Solve panel's Lines control and the K key's cycle
  /** The MapLibre expression for branch colours; branch properties from a map provider's `branchProps` are in reach. */
  line?: (p: MapPalette) => unknown
  bus?: boolean // the stations take the bus values' colouring (ext/providers.ts `BusValueProvider`)
  transient?: boolean // dropped back to Loading when another case opens
  Legend?: ComponentType // the legend's first block while it is on
}
export const colorModes = new Registry<ColorMode>('colour mode')
export const registerColorMode = (c: ColorMode) => colorModes.add(c)

/** The line colourings the K key cycles and the Solve panel offers on `net`: the core's (Loading, kV class, Δ since last edit) and
 * the registered ones it offers, by order (the core's at 10, 20 and 40). */
export function lineColourings(net: Network | null): { id: string; label: string; title?: string }[] {
  const core = [{ id: 'loading', label: 'Loading', order: 10 }, { id: 'kv', label: 'kV class', order: 20 },
    { id: 'delta', label: 'Δ since last edit', title: 'How each line’s flow changed with the last edit', order: 40 }]
  const ext = colorModes.all().filter((c) => c.option && (!net || !c.applies || c.applies(net)))
    .map((c) => ({ id: c.id, label: c.option!.label, title: c.option!.title, order: c.order ?? 50 }))
  return [...core, ...ext].sort((a, b) => a.order - b.order).map(({ id, label, title }) => ({ id, label, ...(title ? { title } : {}) }))
}

/** A contour beyond the core's (voltage, angle, LMP, hosting): a surface of the stations' bus values of `id`'s kind. */
export interface ContourMode extends Ordered {
  title: string
  transient?: boolean // turned off when another case opens
}
export const contourModes = new Registry<ContourMode>('contour mode')
export const registerContourMode = (c: ContourMode) => contourModes.add(c)

// ---- bus values: the prices (or other values) the stations are coloured by ----------------------------------------
export interface BusValues {
  kind: string // 'lmp' is a price (the price ramp); any other kind is matched by a contour of the same id
  v: (number | null)[] // per bus; null: no value (drawn neutral)
  diverging?: boolean // a ramp around zero (residuals, shift factors) instead of the price ramp
  minScale?: number // the diverging ramp spans at least ±minScale
}
/** The first provider (by order) that answers gives the bus values; the OPF's LMPs answer at order 50. */
export interface BusValueProvider extends Ordered {
  values: () => BusValues | null // read signals here: the map follows them
}
export const busValueProviders = new Registry<BusValueProvider>('bus values')
export const registerBusValues = (p: BusValueProvider) => busValueProviders.add(p)

// ---- the map -----------------------------------------------------------------------------------------------------
/** What a module changes in how the map draws the network (map/map.ts). Geometry hooks are read when the features are
 * built; `watchGeometry` reads the signals that rebuild them. State hooks are read on every state push; `watchState`
 * reads the signals that trigger one. For `flows` and `mu`, order below 50 comes before the OPF's own, 50 and above after.
 */
export interface MapProvider extends Ordered {
  route?: (net: Network, k: number) => [number, number][] | null // a branch's drawn path (from-end first)
  dashed?: (net: Network, k: number) => boolean // a branch drawn dashed
  placed?: (net: Network, subKey: number) => boolean // false: the station (and its branches) is not drawn, nor contoured
  revealUnplaced?: () => boolean // draw unplaced stations anyway (ringed)
  hidden?: (net: Network, subBuses: number[]) => boolean // a station never drawn (a line junction)
  branchProps?: (net: Network, k: number) => Record<string, number> // feature properties for colour expressions
  layers?: (p: MapPalette, offset: unknown) => unknown[] // layers added under the highlights
  watchGeometry?: () => void
  flows?: () => { p: ArrayLike<number>; loading: ArrayLike<number | null> } | null
  mu?: () => ArrayLike<number> | null | undefined
  delta?: (net: Network) => ((k: number) => number) | null // Δ-flow colouring (in % of 25) instead of the last solve's
  highlight?: (branches: Map<number, number>) => void // branch highlight codes (map/map.ts pushHighlights)
  hidesBinding?: () => boolean // the OPF's binding branches are not highlighted
  watchState?: () => void
  watchHighlights?: () => void
}
export const mapProviders = new Registry<MapProvider>('map provider')
export const registerMapProvider = (p: MapProvider) => mapProviders.add(p)

/** How a tool's overlay points of one role are drawn (S.overlay): stroke and label colour, fill, sizes. */
export interface OverlayRole extends Ordered {
  stroke: (p: MapPalette) => string
  fill?: (p: MapPalette) => string // default: none
  radius?: number // default 7
  fillOpacity?: number // default 0.3
  strokeWidth?: number // default 2.2
  textSize?: number // default 12
}
export const overlayRoles = new Registry<OverlayRole>('overlay role')
export const registerOverlayRole = (r: OverlayRole) => overlayRoles.add(r)

// ---- the legend, the tooltip ------------------------------------------------------------------------------------
/** A block of the network legend, after the contour's (render nothing when it does not apply). */
export interface LegendBlock extends Ordered { Component: ComponentType }
export const legendBlocks = new Registry<LegendBlock>('legend block')
export const registerLegendBlock = (b: LegendBlock) => legendBlocks.add(b)

/** Additions to the map's hover tooltip on a grid case: a note after a branch's kind ("345 kV · line · calibrated"). */
export interface TooltipPart extends Ordered { branchNote?: (net: Network, k: number) => string | null }
export const tooltipParts = new Registry<TooltipPart>('tooltip part')
export const registerTooltipPart = (t: TooltipPart) => tooltipParts.add(t)

// ---- sessions, panels, the welcome view ---------------------------------------------------------------------------
/** Called as a case opens (actions.ts openCase): `reset` inside the batch that installs the new session, to drop this
 * module's state of the last one; `opened` once the session is live. */
export interface SessionHook extends Ordered {
  reset?: () => void
  opened?: (net: Network) => Promise<void> | void
}
export const sessionHooks = new Registry<SessionHook>('session hook')
export const registerSessionHook = (h: SessionHook) => sessionHooks.add(h)

/** A section of a tool's panel (`tool`: its id), where the panel renders its registered sections. */
export interface PanelSection extends Ordered { tool: string; Component: ComponentType }
export const panelSections = new Registry<PanelSection>('panel section')
export const registerPanelSection = (s: PanelSection) => panelSections.add(s)
export const sectionsFor = (tool: string) => panelSections.all().filter((s) => s.tool === tool)

/** Where the Time series tool's hours come from, beside its sample day and inputs file: a backend provider (a plug-in's
 * `hourly_inputs`, listed at GET /api/timeseries/inputs, `id` its name) and the rows that pick its days and vintages
 * (docs/timeseries.md, "The inputs: a file or a provider"). */
export interface TimeseriesSourceProps { opts: TsOptions; set: (p: Partial<TsOptions>) => void }
export interface TimeseriesSource extends Ordered { label: string; title?: string; Section: ComponentType<TimeseriesSourceProps> }
export const timeseriesSources = new Registry<TimeseriesSource>('time-series source')
export const registerTimeseriesSource = (s: TimeseriesSource) => timeseriesSources.add(s)

/** The Solve panel's imported-model card: labels for placements an importer reports, and rows (`dt`/`dd` pairs). */
export interface ImportedPart extends Ordered { placements?: Record<string, string>; Rows?: ComponentType }
export const importedParts = new Registry<ImportedPart>('imported-model part')
export const registerImportedPart = (p: ImportedPart) => importedParts.add(p)

/** The welcome view: a clause after the description's list of what the studio does ("then …"), and a section shown
 * before "Start here" (`Section` renders nothing when it does not apply; `hasDefault`: a default case is built). */
export interface WelcomePart extends Ordered { clause?: string; Section?: ComponentType<{ hasDefault: boolean }> }
export const welcomeParts = new Registry<WelcomePart>('welcome part')
export const registerWelcomePart = (w: WelcomePart) => welcomeParts.add(w)
