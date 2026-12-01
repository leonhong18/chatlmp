import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks'
import { api, type LODFPayload } from '../api'
import * as A from '../actions'
import * as F from '../format'
import { colorModes, contourModes, legendBlocks, lineColourings, tooltipParts, welcomeParts } from '../ext/providers'
import { contourScale, fitAll, flyToBranches, flyToSub, hover, override, unrated } from '../map/map'
import * as S from '../store'
import { LOAD_STOPS, THEMES, theme, VOLT_STOPS } from '../themes/themes'
import { allTools, everyTool, getTool, liveTool } from '../tools'
import { selectContingency } from '../tools/contingency'
import { allPages, setView } from '../pages/registry'
import { onPage, PageHost, pageKey, PageSummary, views, ViewSwitch } from '../pages/shell'
import { Icon, Mark } from './icons'
import { EditsButton, EditsDrawer } from './edit-list'
import { LegendFrame } from './legend-frame'
import { type InspectorProps, inspectorActions, inspectorSections } from './inspector-registry'
import { OpenCaseDialog } from './open-case'
import { CopyDialog } from './copy-dialog'
import { ErrorState, Kbd, Loading } from './widgets'
import { useModal } from './modal'

const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform)
// The welcome view's and the palette's agent action: one name, one description.
const AGENTS = { title: 'Agents', description: 'Copy the line that connects your agent, then follow what it runs in Runs' }
const MOD = IS_MAC ? '⌘' : 'Ctrl '

// ---- top bar ----------------------------------------------------------------------------------------
// `p` is the readout's priority when the top bar is narrow (useFit): higher numbers go first, 1 last.
function Readout(props: { label: string; value: string; unit?: string; tone?: string; title?: string; onClick?: () => void; p?: number }) {
  const Tag = props.onClick ? 'button' : 'div'
  return (
    <Tag class={`ro ${props.tone || ''}`} title={props.title} onClick={props.onClick} data-p={props.p ?? 3}>
      <span class="ro-l">{props.label}</span>
      <span class="ro-v">{props.value}{props.unit && <small>{props.unit}</small>}</span>
    </Tag>
  )
}

function SummaryBar() {
  const Kind = S.caseKind.value?.Summary // a kind of case with its own readouts (ext/providers.ts CaseKind)
  if (Kind) return <Kind />
  const r = S.result.value
  const o = S.opf.value
  const fail = S.acFailure.value
  if (!r) return <div class="summary" />
  const ov = override.value
  if (o && S.colorMode.value === 'price') {
    const os = o.summary
    const over = o.binding.filter((b) => b.violation > 0.01).length
    return (
      <div class="summary" aria-label="OPF summary">
        <Readout p={3} label="Load" value={F.mw(os.load_mw)} unit="MW" />
        <Readout p={4} label="Generation" value={F.mw(os.gen_mw)} unit="MW" />
        <Readout p={5} label="Losses" value="0" unit="MW" title="DC-OPF is lossless: its LMPs have no loss component" />
        <Readout p={1} label="Max loading" value={F.pct(os.max_loading)} tone={os.max_loading > 100.05 ? 'hot' : os.max_loading > 99.9 ? 'warn' : ''} />
        <Readout p={1} label="Binding" value={F.count(os.binding)} tone={over ? 'hot' : os.binding ? 'warn' : 'ok'} title={`${over} limits violated at the penalty price`} />
        <Readout p={4} label="OPF · HiGHS" value={F.ms(os.solve_ms)} title={`${o.status}, ${os.backend}`} />
        <Readout p={1} label="λ" value={F.usd(o.lambda)} unit="/MWh" title="System lambda (reference-bus price)" />
      </div>
    )
  }
  const s = r.summary
  const viol = s.violations.overloads + s.violations.voltage
  const worst = s.max_loading_branch
  return (
    <div class={`summary ${fail ? 'stale' : ''}`} aria-label="Solution summary">
      <Readout p={3} label="Load" value={F.mw(s.load_mw)} unit="MW" />
      <Readout p={4} label="Generation" value={F.mw(s.gen_mw)} unit="MW" />
      <Readout p={5} label="Losses" value={r.mode === 'ac' ? F.mw1(s.losses_mw) : '0'} unit="MW" title={r.mode === 'dc' ? 'DC power flow is lossless' : 'I²R losses on all branches'} />
      <Readout p={1} label="Max loading" value={F.pct(s.max_loading)} tone={(s.max_loading ?? 0) > 100 ? 'hot' : (s.max_loading ?? 0) > 90 ? 'warn' : ''}
        title={worst >= 0 ? S.branchName(worst) : ''} onClick={worst >= 0 ? () => { S.selection.value = { kind: 'branch', id: worst }; flyToBranches([worst]) } : undefined} />
      <Readout p={1} label="Violations" value={F.count(viol)} tone={viol ? 'hot' : 'ok'}
        title={`${s.violations.overloads} branch overloads · ${s.violations.voltage} voltage`} />
      {fail ? (
        <Readout p={1} label={`AC · ${fail.summary.iterations} it`} value="diverged" tone="hot" title={`${fail.diagnostics.message}; the map shows the last solution`} />
      ) : (
        <Readout p={2} label={r.mode === 'ac' ? `AC · ${s.iterations} it` : 'DC'} value={F.ms(s.solve_ms)}
          title={r.mode === 'ac' ? 'Newton-Raphson converged' : 'Linear solve with a cached LU factorization'} />
      )}
      {o && <Readout p={4} label="λ" value={F.usd(o.lambda)} unit="/MWh" title="System lambda from the last OPF" />}
      {ov && <span class="ro-note" data-p="2" title={ov.label}>post-contingency view</span>}
      {fail && <span class="ro-note hot" data-p="1" title="The last AC solve did not converge">last solution shown</span>}
    </div>
  )
}

function ThemeMenu() {
  const open = S.themeMenuOpen.value
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const h = (e: MouseEvent) => { if (open && ref.current && !ref.current.contains(e.target as Node)) S.themeMenuOpen.value = false }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [open])
  return (
    <div class="theme-menu" ref={ref}>
      <button class="icon-btn" aria-label="Theme" aria-expanded={open} title="Theme and mode (Y)" onClick={() => (S.themeMenuOpen.value = !open)}><Icon.theme size={18} /></button>
      {open && (
        <div class="pop theme-pop" role="dialog" aria-label="Theme">
          <div class="theme-cards">
            {THEMES.map((t) => {
              const m = t.modes[S.mode.value]
              return (
                <button class={`theme-card ${S.themeId.value === t.id ? 'on' : ''}`} aria-pressed={S.themeId.value === t.id} onClick={() => S.setTheme(t.id)}>
                  <span class="theme-strip">{m.grid.load.slice(1).map((c) => <i style={{ background: c }} />)}</span>
                  <b style={{ fontFamily: t.ui.display, letterSpacing: t.ui.titleTrack, textTransform: t.ui.titleCase as any, fontWeight: t.ui.titleWeight as any }}>{t.name}</b>
                  <small>{t.blurb}</small>
                </button>
              )
            })}
          </div>
          <div class="seg seg-sm full">
            {(['light', 'dark', 'auto'] as const).map((m) => (
              <button aria-pressed={S.modePref.value === m} onClick={() => S.setModePref(m)}>{m === 'auto' ? 'Auto' : m === 'light' ? 'Light' : 'Dark'}</button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function CasePicker() {
  const net = S.network.value
  const opt = (c: (typeof S.cases.value)[number]) => <option value={c.id} disabled={!c.available} title={c.available ? c.description : c.reason}>{c.title}{c.available ? '' : ' (not built)'}</option>
  const uploaded = S.cases.value.filter((c) => c.uploaded)
  return (
    <div class="case-pick-wrap">
      <label class="case-pick" title={net?.case.terms}>
        <select aria-label="Case" class={net?.imported ? 'uploaded' : ''} title={net?.imported ? net.case.name : undefined} value={S.caseId.value} onChange={(e) => A.openCase((e.target as HTMLSelectElement).value)}>
          {uploaded.length ? <>
            <optgroup label="Built-in">{S.cases.value.filter((c) => !c.uploaded).map(opt)}</optgroup>
            <optgroup label="Uploaded">{uploaded.map(opt)}</optgroup>
          </> : S.cases.value.map(opt)}
        </select>
        {net && <span class="case-meta">{F.count(net.case.buses)} buses · {F.count(net.case.branches)} branches</span>}
      </label>
      <button class="icon-btn sm" aria-label="Open case…" title="Open case…: import a PSS/E, CIM, MATPOWER, PowerWorld or PyPSA model from this machine"
        onClick={() => (S.openCaseDialog.value = {})}><Icon.upload size={16} /></button>
    </div>
  )
}

// The open case's notice (its provider's own text: what the model is and is not), whole, in a bar under the top bar on
// every view, the pages included: it wraps, never cut to an ellipsis. Everything under the top bar starts below it (its
// height is `--notice-h` on the shell, styles/app.css). On a page, where the case picker is not shown, it names the case.
function CaseNotice() {
  const net = S.network.value
  const notice = net?.case.notice
  const ref = useRef<HTMLElement>(null)
  useLayoutEffect(() => {
    const el = ref.current
    const shell = el?.parentElement
    if (!el || !shell) return
    const fit = () => shell.style.setProperty('--notice-h', `${Math.ceil(el.getBoundingClientRect().height)}px`)
    fit()
    const ro = new ResizeObserver(fit)
    ro.observe(el)
    return () => { ro.disconnect(); shell.style.removeProperty('--notice-h') }
  }, [!!notice])
  if (!notice) return null
  const title = S.cases.value.find((c) => c.id === S.caseId.value)?.title ?? net!.case.name
  return (
    <aside class="case-notice" aria-label="Case notice" ref={ref}>
      {onPage() && <b>{title}: </b>}{notice}
    </aside>
  )
}

// Readouts that do not fit the top bar are hidden whole, lowest priority first (data-p), so none is cut mid-word or
// overlaps a button. Priority 1 goes only once nothing else is left: a narrow window keeps the readouts that fit rather
// than spilling all of them. It runs when the bar resizes and whenever a readout appears, goes or changes its text.
function useFit(ref: { current: HTMLElement | null }) {
  useLayoutEffect(() => {
    const bar = ref.current
    if (!bar) return
    const fit = () => {
      const row = bar.querySelector<HTMLElement>('.summary')
      if (!row) return
      const all = [...row.children] as HTMLElement[]
      all.forEach((c) => c.classList.remove('ro-cut'))
      const items = all.filter((c) => c.offsetWidth > 0) // the stylesheet may hide some (narrow widths, a phone)
      const gap = parseFloat(getComputedStyle(row).columnGap) || 0
      let need = items.reduce((w, c) => w + c.offsetWidth, 0) + gap * Math.max(0, items.length - 1)
      const order = items.map((c, i) => ({ c, i, p: Number(c.dataset.p ?? 3) })).sort((a, b) => b.p - a.p || b.i - a.i)
      for (const o of order) {
        if (need <= row.clientWidth) break
        need -= o.c.offsetWidth + gap
        o.c.classList.add('ro-cut')
      }
    }
    fit()
    const ro = new ResizeObserver(fit)
    ro.observe(bar)
    const mo = new MutationObserver(fit)
    mo.observe(bar, { childList: true, subtree: true, characterData: true })
    return () => { ro.disconnect(); mo.disconnect() }
  }, [])
}

function TopBar() {
  const h = S.history.value
  const page = onPage()
  const ref = useRef<HTMLElement>(null)
  useFit(ref)
  return (
    <header class="topbar" ref={ref}>
      <h1 class="brand">
        <button class="brand-btn" title="Welcome: what Chat LMP is, the cases and the shortcuts" onClick={() => (S.welcomeOpen.value = true)}>
          <Mark /><span>Chat LMP</span>
        </button>
      </h1>
      <ViewSwitch />
      {page ? <PageSummary /> : <>{S.cases.value.length > 0 && <CasePicker />}<SummaryBar /></>}
      <div class="top-actions">
        {!page && <>
          <EditsButton />
          <button class="icon-btn" aria-label="Undo" title={h.undo.length ? `Undo: ${h.undo[h.undo.length - 1].label} (${MOD}Z)` : 'Nothing to undo'} disabled={!h.undo.length} onClick={() => A.undo()}><Icon.undo size={18} /></button>
          <button class="icon-btn" aria-label="Redo" title={h.redo.length ? `Redo: ${h.redo[0].label} (⇧${MOD}Z)` : 'Nothing to redo'} disabled={!h.redo.length} onClick={() => A.redo()}><Icon.redo size={18} /></button>
        </>}
        <button class="icon-btn" aria-label="Find" title="Find a substation, branch, case or command (/)" onClick={() => (S.paletteOpen.value = true)}><Icon.search size={18} /></button>
        <ThemeMenu />
        <button class="icon-btn" aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)" onClick={() => (S.helpOpen.value = true)}><Icon.keyboard size={18} /></button>
      </div>
    </header>
  )
}

// ---- tool rail + panel -----------------------------------------------------------------------------
function activate(id: string) {
  if (S.activeTool.value === id && S.panelOpen.value) {
    S.panelOpen.value = false
    return
  }
  S.activeTool.value = id
  S.panelOpen.value = true
  S.pickTarget.value = null
  if (id !== 'contingency' && override.value) selectContingency(null)
  if (id !== 'transfer' && S.colorMode.value === 'ptdf') S.colorMode.value = 'loading'
  if (id === 'transfer' && S.ptdf.value) S.colorMode.value = 'ptdf'
  if (id === 'opf' && S.opf.value) S.colorMode.value = 'price'
  if (id !== 'opf' && S.colorMode.value === 'price' && id !== 'lab' && !S.caseKind.value?.priceBase) S.colorMode.value = 'loading'
  getTool(id)?.onActivate?.()
}

function Rail() {
  return (
    <nav class="rail" aria-label="Tools">
      {allTools().map((t) => (
        <button class={`rail-btn ${S.activeTool.value === t.id ? 'on' : ''}`} aria-pressed={S.activeTool.value === t.id}
          title={`${t.title} (${t.key.toUpperCase()})`} onClick={() => activate(t.id)}>
          <t.icon size={20} />
          <span>{t.title}</span>
        </button>
      ))}
      <div class="rail-spacer" />
      <button class={`rail-btn ${S.animate.value ? '' : 'dim'}`} aria-pressed={S.animate.value} title="Flow animation (F)" onClick={() => (S.animate.value = !S.animate.value)}>
        {S.animate.value ? <Icon.pause size={18} /> : <Icon.play size={18} />}<span>Flow</span>
      </button>
    </nav>
  )
}

// Open a tool's panel (the palette); `activate` toggles it, as the rail and the keys do.
function openTool(id: string) {
  if (S.activeTool.value !== id || !S.panelOpen.value) activate(id)
}

function ToolPanel() {
  const t = getTool(S.activeTool.value)
  if (!t) return null
  const st = t.status?.()
  const c = S.cases.value.find((x) => x.id === S.caseId.value)
  return (
    <aside class={`panel ${S.panelOpen.value ? 'open' : ''}`} aria-label={`${t.title} panel`} aria-hidden={!S.panelOpen.value}>
      <header class="panel-h">
        <div class="panel-t">
          <h2>{t.title}</h2>
          <span class="panel-case" title={S.network.value?.case.name}>{c?.title ?? S.network.value?.case.name}</span>
        </div>
        {st && <span class={`tool-status t-${st.tone}`} data-tone={st.tone} title={`${t.title}: ${st.label}`}>{st.label}</span>}
        <button class="icon-btn sm" aria-label="Collapse panel" title="Collapse ( [ )" onClick={() => (S.panelOpen.value = false)}><Icon.close size={16} /></button>
      </header>
      <t.Panel />
    </aside>
  )
}

// ---- inspector --------------------------------------------------------------------------------------
// Rows and buttons other modules register for the selected element (ui/inspector-registry.ts).
function InspectorSections(props: InspectorProps & { block?: boolean; head?: boolean }) {
  return <>{inspectorSections(props.kind, props.block, props.head).map((p) => <p.Component key={p.id} kind={props.kind} id={props.id} />)}</>
}
function InspectorActions(props: InspectorProps) {
  return <>{inspectorActions(props.kind).map((p) => <p.Component key={p.id} kind={props.kind} id={props.id} />)}</>
}

function BranchInspector(props: { k: number }) {
  const k = props.k
  const net = S.network.value!
  const st = S.wstate.value
  const r = S.result.value
  const o = S.opf.value
  const [lodf, setLodf] = useState<LODFPayload | null>(null)
  useEffect(() => {
    setLodf(null)
    let live = true
    api.lodf(net.session, k).then((l) => live && setLodf(l)).catch(() => {})
    return () => { live = false }
  }, [k, S.history.value.version])
  const b = net.branches
  const on = st ? st.branch_on[k] === 1 : true
  const p = r?.branch.p[k]
  const q = r?.branch.q?.[k]
  const load = r?.branch.loading[k]
  const mu = o?.branch.mu[k]
  return (
    <>
      <header class="insp-h">
        <span class="insp-kind">{b.kind[k] === 't' ? 'Transformer' : 'Line'} · {F.kv(b.kv[k])}</span>
        <h2>{S.branchName(k)}</h2>
      </header>
      <div class="insp-big">
        <div><span class="ro-l">Flow</span><b>{on ? F.mw1(p) : '—'}</b><small>MW</small></div>
        <div><span class="ro-l">Loading</span><b class={(load ?? 0) > 100 ? 'hot' : (load ?? 0) > 90 ? 'warn' : ''}>{on ? F.pct(load) : 'open'}</b></div>
      </div>
      <InspectorSections kind="branch" id={k} head />
      <dl class="kv">
        <dt>From</dt><dd title={`Bus ${net.buses.id[b.f[k]]}`}>{net.buses.name[b.f[k]]}</dd>
        <dt>To</dt><dd title={`Bus ${net.buses.id[b.t[k]]}`}>{net.buses.name[b.t[k]]}</dd>
        {q !== undefined && on && <><dt>Reactive</dt><dd>{F.mw1(q)} MVAr</dd></>}
        {mu !== undefined && mu !== 0 && <><dt>Shadow price</dt><dd class="warn">{F.usd(Math.abs(mu))}/MWh</dd></>}
        <InspectorSections kind="branch" id={k} />
      </dl>
      <InspectorSections kind="branch" id={k} block />
      <div class="insp-actions">
        <button class={`btn ${on ? 'danger' : 'primary'}`} onClick={() => A.toggleBranch(k)}>{on ? 'Open branch' : 'Close branch'}</button>
        <InspectorActions kind="branch" id={k} />
      </div>
      {on && lodf && !lodf.radial && ( // an open branch cannot trip: its list would describe a closing instead
        <section class="sec">
          <header class="sec-h"><h3>If this branch trips</h3><span class="sec-aside">LODF · {F.ms(lodf.ms)}</span></header>
          {lodf.top.slice(0, 6).map((t) => (
            <button class="kv-row" onClick={() => { S.selection.value = { kind: 'branch', id: t.branch } }}>
              <span>{t.label}</span><b>{F.signedPct(t.lodf * 100, 0)}</b>
            </button>
          ))}
        </section>
      )}
      {on && lodf?.radial && <p class="hint">Radial branch: opening it islands part of the network.</p>}
    </>
  )
}

function SubInspector(props: { idx: number }) {
  const tp = S.topo.value!
  const net = S.network.value!
  const r = S.result.value
  const o = S.opf.value
  const sub = tp.subs[props.idx]
  const setEnd = (which: 'source' | 'sink') => {
    let best = sub.buses[0]
    for (const b of sub.buses) if (net.buses.kv[b] > net.buses.kv[best]) best = b
    A.setTransferEnds({ [which]: { kind: 'bus', id: net.buses.id[best], label: net.buses.name[best] } }) // the ends change at once
    S.activeTool.value = 'transfer'
    S.panelOpen.value = true
  }
  return (
    <>
      <header class="insp-h">
        <span class="insp-kind">Substation · {net.areas[String(sub.area)] || `Area ${sub.area}`}</span>
        <h2>{sub.name}</h2>
      </header>
      <table class="tbl">
        <thead><tr><th>Bus</th><th>kV</th><th>V pu</th><th>θ°</th><th>Load</th>{o && <th>LMP</th>}</tr></thead>
        <tbody>
          {sub.buses.map((b) => (
            <tr>
              <td title={net.buses.name[b]}>{net.buses.id[b]}</td>
              <td>{net.buses.kv[b]}</td>
              <td class={r?.bus.vm && (r.bus.vm[b] < net.buses.vmin[b] || r.bus.vm[b] > net.buses.vmax[b]) ? 'hot' : ''}>{r?.bus.vm ? F.pu(r.bus.vm[b]) : '—'}</td>
              <td>{F.num(r?.bus.va[b], 2)}</td>
              <td>{F.mw(net.buses.pd[b])}</td>
              {o && <td>{F.usd(o.bus.lmp[b])}</td>}
            </tr>
          ))}
        </tbody>
      </table>
      {inspectorSections('sub').length > 0 && <dl class="kv insp-ext"><InspectorSections kind="sub" id={props.idx} /></dl>}
      <InspectorSections kind="sub" id={props.idx} block />
      <div class="insp-actions">
        <button class="btn" onClick={() => setEnd('source')}>Transfer source</button>
        <button class="btn" onClick={() => setEnd('sink')}>Transfer sink</button>
        <InspectorActions kind="sub" id={props.idx} />
      </div>
    </>
  )
}

function Inspector() {
  const sel = S.selection.value
  if (!sel || !S.network.value) return null
  // a kind of case may bring its own inspectors (ext/providers.ts CaseKind)
  const Branch = S.caseKind.value?.BranchInspector ?? BranchInspector
  const Sub = S.caseKind.value?.SubInspector ?? SubInspector
  return (
    <aside class="inspector open" aria-label="Inspector">
      <button class="icon-btn sm insp-close" aria-label="Close inspector" title="Close (Esc)" onClick={() => (S.selection.value = null)}><Icon.close size={16} /></button>
      {sel.kind === 'branch' ? <Branch k={sel.id} /> : <Sub idx={sel.id} />}
    </aside>
  )
}

// ---- legend, tooltip, toasts ------------------------------------------------------------------------
function Legend() {
  const Kind = S.caseKind.value?.Legend // a kind of case with its own legend (ext/providers.ts CaseKind): its content,
  if (Kind) return <LegendFrame><Kind /></LegendFrame> // in the one legend landmark
  const t = theme(S.themeId.value)
  const m = t.modes[S.mode.value]
  const g = m.grid
  const cm = S.colorMode.value
  const cs = contourScale.value
  const r = S.result.value
  const ramp = (cols: string[]) => `linear-gradient(90deg, ${cols.join(', ')})`
  let title = 'Branch loading', cols = g.load, ticks: string[] = LOAD_STOPS.map((s) => `${s}`)
  if (cm === 'loading' && unrated()) { title = 'Flow, % of the largest (case has no ratings)'; ticks = ['0', '40', '70', '90', '100', ''] }
  if (cm === 'kv') { title = 'Voltage class'; cols = []; ticks = [] }
  if (cm === 'ptdf') { title = 'Transfer share |PTDF|'; cols = g.sens; ticks = ['0', '', '', '', '', 'max'] }
  if (cm === 'delta') { title = unrated() ? 'Δ |flow| since last edit, % of the largest flow' : 'Δ loading since last edit'; cols = [g.neg, g.load[0], g.pos]; ticks = ['−25%', '0', '+25%'] }
  if (cm === 'price') { title = 'Network'; cols = []; ticks = [] }
  const ModeLegend = colorModes.get(cm)?.Legend // a registered colouring's own first block
  const ToolLegend = getTool(S.activeTool.value)?.Legend // the active tool's block, in place of the OPF's LMP one
  return (
    <LegendFrame>
      <div class="lg-block">
        {ModeLegend ? <ModeLegend /> : <h3>{title}{cm === 'loading' && !unrated() && <small> % of rating</small>}</h3>}
        {ModeLegend ? null : cm === 'kv' ? (
          <div class="lg-kv">{[['v345', '345 kV'], ['v230', '230 kV'], ['v115', '115–161 kV'], ['dist', '< 69 kV']].map(([k, l]) => <span><i style={{ background: m.volt[k] }} />{l}</span>)}</div>
        ) : cm === 'price' ? (
          <div class="lg-kv one"><span><i style={{ background: g.hl, height: '4px' }} />binding limit (shadow price &gt; 0)</span><span><i style={{ background: g.load[2] }} />other branches, by loading</span></div>
        ) : (
          <>
            <div class="lg-ramp" style={{ background: ramp(cols) }} />
            <div class="lg-ticks">{ticks.map((x) => <span>{x}</span>)}</div>
          </>
        )}
      </div>
      {r?.mode === 'ac' && cm !== 'price' && (
        <div class="lg-block">
          <h3>Bus voltage <small>pu</small></h3>
          <div class="lg-ramp" style={{ background: ramp(g.volt.map((c, i) => (i === 2 ? g.busFill : c))) }} />
          <div class="lg-ticks">{VOLT_STOPS.map((v) => <span>{F.num(v, 2)}</span>)}</div>
        </div>
      )}
      {ToolLegend && <ToolLegend />}
      {cm === 'price' && S.opf.value && !ToolLegend && (
        <div class="lg-block">
          <h3>LMP <small>$/MWh</small></h3>
          <div class="lg-ramp" style={{ background: ramp(g.price) }} />
          <div class="lg-ticks"><span>{F.usd(S.opf.value.summary.lmp_min)}</span><span>{F.usd(S.opf.value.summary.lmp_max)}</span></div>
        </div>
      )}
      {cs && (
        <div class="lg-block">
          <h3>{cs.kind === 'voltage' ? <>Voltage contour <small>pu</small></> : cs.kind === 'lmp' ? <>LMP contour <small>$/MWh</small></> : cs.kind === 'hosting'
            ? <>{S.hostingMap.value?.side === 'load' ? 'Load hosting' : 'Injection capability'} <small>MW, {S.hostingMap.value?.n1 === false ? 'base case' : 'N-1'}</small></>
            : cs.kind === 'angle' ? <>Angle contour <small>°</small></> : contourModes.get(cs.kind)?.title ?? cs.kind}</h3>
          <div class="lg-steps">{cs.colors.map((c) => <i style={{ background: c }} />)}</div>
          {cs.kind === 'hosting'
            ? <div class="lg-ticks">{cs.thresholds.map((t) => <span>{F.count(Math.max(0, t))}</span>)}</div>
            : <div class="lg-ticks"><span>{F.num(cs.thresholds[1], cs.kind === 'voltage' ? 2 : 1)}</span><span>{F.num(cs.thresholds[cs.thresholds.length - 1], cs.kind === 'voltage' ? 2 : 1)}</span></div>}
        </div>
      )}
      {legendBlocks.all().map((b) => <b.Component key={b.id} />)}
      {(S.editedMarks.value.branches.size > 0 || S.editedMarks.value.subs.size > 0) && (
        <div class="lg-block lg-tier lg-edits">
          {S.editedMarks.value.branches.size > 0 && <span><i class="lg-edit" />edited branch: rating, impedance or tap ({S.editedMarks.value.branches.size})</span>}
          {S.editedMarks.value.subs.size > 0 && <span><i class="lg-edit-dot" />substation with an edited unit or load ({S.editedMarks.value.subs.size})</span>}
          <button class="link" onClick={() => (S.editsOpen.value = true)}>Open the edit list</button>
        </div>
      )}
      {S.network.value && (S.network.value.branches.user?.includes(true) || S.network.value.buses.user?.includes(true)
        || S.network.value.gens.user?.includes(true) || S.network.value.loads?.user.includes(true)) && (
        <div class="lg-block lg-tier lg-built">
          <span><i class="lg-user" />added by you: a dashed branch, a ringed station <i class="lg-user-ring" /></span>
        </div>
      )}
      <div class="lg-foot"><span class="lg-flow" /> flow direction · speed ∝ MW <span class="lg-out" /> open</div>
    </LegendFrame>
  )
}

// what registered tooltip parts add after a branch's kind (ext/providers.ts registerTooltipPart)
const notes = (net: NonNullable<typeof S.network.value>, k: number) =>
  tooltipParts.all().map((t) => t.branchNote?.(net, k)).filter(Boolean).map((n) => ` · ${n}`).join('')

function Tooltip() {
  const h = hover.value
  const net = S.network.value
  const tp = S.topo.value
  if (!h || !net || !tp) return null
  const r = S.result.value
  const o = S.opf.value
  const ov = override.value
  let body
  const kindBody = S.caseKind.value?.tooltip?.(h.kind, h.id) // a kind of case with its own tooltip
  if (kindBody != null) {
    const x = Math.min(h.x + 16, window.innerWidth - 280)
    return <div class="tooltip" style={{ left: `${x}px`, top: `${h.y + 64}px` }}>{kindBody}</div>
  }
  if (h.kind === 'branch') {
    const k = h.id
    const on = S.wstate.value?.branch_on[k] === 1
    const p = ov ? ov.p[k] : r?.branch.p[k]
    const l = ov ? ov.loading[k] : r?.branch.loading[k]
    const pt = S.colorMode.value === 'ptdf' ? S.ptdf.value?.ptdf[k] : undefined
    body = (
      <>
        <b>{S.branchName(k)}</b>
        <span>{F.kv(net.branches.kv[k])} · {net.branches.kind[k] === 't' ? 'transformer' : 'line'}{on ? '' : ' · open'}{notes(net, k)}</span>
        {on && <span class="tt-v">{F.mw1(Math.abs(p ?? 0))} MW · <b class={(l ?? 0) > 100 ? 'hot' : ''}>{F.pct(l)}</b></span>}
        {pt !== undefined && <span class="tt-v">PTDF {F.signedPct(pt * 100)}</span>}
        {o && S.colorMode.value === 'price' && o.branch.mu[k] !== 0 && <span class="tt-v warn">μ {F.usd(Math.abs(o.branch.mu[k]))}/MWh</span>}
      </>
    )
  } else {
    const s = tp.subs[h.id]
    let best = s.buses[0]
    for (const b of s.buses) if (net.buses.kv[b] > net.buses.kv[best]) best = b
    body = (
      <>
        <b>{s.name}</b>
        <span>{s.buses.length} bus{s.buses.length > 1 ? 'es' : ''} · {F.kv(s.kv)}</span>
        {r?.bus.vm && <span class="tt-v">{F.pu(r.bus.vm[best])} pu · {F.num(r.bus.va[best], 1)}°</span>}
        {o && <span class="tt-v">LMP {F.usd(o.bus.lmp[best])}</span>}
      </>
    )
  }
  const x = Math.min(h.x + 16, window.innerWidth - 280)
  return <div class="tooltip" style={{ left: `${x}px`, top: `${h.y + 64}px` }}>{body}</div>
}

function Toasts() {
  // a case being opened has its own card over the map (CaseStatus)
  const busy = S.busy.value && !(S.loadingCase.value && !onPage() && S.busy.value === 'Loading case') ? S.busy.value : null
  return (
    <div class="toasts" role="status" aria-live="polite">
      {busy && <div class="toast busy"><span class="spin" />{busy}…</div>}
      {S.toasts.value.map((t) => <div class={`toast ${t.tone}`}>{t.text}</div>)}
    </div>
  )
}

// Opening a case (large ones take seconds), and what to do when it fails or the API is down.
function CaseStatus() {
  const id = S.loadingCase.value
  const err = S.caseError.value
  const lost = S.sessionLost.value
  const title = (x: string) => S.cases.value.find((c) => c.id === x)?.title ?? x
  let card
  if (S.bootError.value) {
    card = <ErrorState title="The Chat LMP API is not answering" message={S.bootError.value} onRetry={() => A.boot()}
      hint={<>Start it with <code>scripts/dev</code>, then retry.</>} />
  } else if (lost && !id) {
    const n = lost.edits.length
    card = (
      <ErrorState title="This session has ended"
        message={`The server no longer has it: it restarted, or closed its least recently used sessions. The map shows its last state.`}>
        {n > 0 && <button class="btn primary" onClick={() => A.reopenLost(true)}>Reopen with {n} edit{n === 1 ? '' : 's'}</button>}
        <button class={`btn${n > 0 ? '' : ' primary'}`} onClick={() => A.reopenLost(false)}>Open {title(lost.caseId)} fresh</button>
      </ErrorState>
    )
  } else if (err && !id) {
    card = (
      <ErrorState title={`${title(err.id)} could not be opened`} message={err.message} onRetry={() => A.openCase(err.id)}>
        <button class="btn" onClick={() => { S.caseError.value = null; S.welcomeOpen.value = true }}>Choose another case</button>
        {S.network.value && <button class="btn" onClick={() => (S.caseError.value = null)}>Keep {title(S.caseId.value)}</button>}
      </ErrorState>
    )
  } else if (id) {
    const c = S.cases.value.find((x) => x.id === id)
    card = <>
      <Loading>Opening {title(id)}</Loading>
      {c && <p class="hint">{c.description}</p>}
      <p class="hint small">Building the network and solving {S.solveMode.value.toUpperCase()}; the largest cases take a few seconds.</p>
    </>
  } else return null
  return <div class="case-status"><div class="case-card">{card}</div></div>
}

// The welcome view: what Chat LMP is, every case (unavailable ones with their reason) and quick actions.
// Shown on a first visit without a deep link; the logo and the palette bring it back.
function Welcome() {
  const ref = useRef<HTMLDivElement>(null)
  useModal(ref, S.welcomeOpen.value, () => S.closeWelcome())
  useEffect(() => { if (S.welcomeOpen.value) A.loadAgentInfo(true) }, [S.welcomeOpen.value]) // the CLI's name
  if (!S.welcomeOpen.value) return null
  const agent = S.agentInfo.value
  const cases = S.cases.value
  const info = (id: string) => cases.find((c) => c.id === id)
  const open = (id: string, solve?: 'ac' | 'dc') => {
    S.closeWelcome()
    setView('network')
    const here = id === S.caseId.value && !!S.network.value
    if (solve && solve !== S.solveMode.value && here) { A.solve(solve); return }
    if (solve) S.solveMode.value = solve
    if (!here) A.openCase(id)
  }
  const go = (v: string) => { S.closeWelcome(); setView(v) }
  // The default case (the grid reconstructed from public data, once it is built) leads, AC-solved, then the cases the
  // API offers for a first try (`quick`: the samples, which need no data built), two cases in all. The cases by their
  // own titles (one name per thing), with what opening them does.
  const def = cases.find((c) => c.default && c.available)
  const quick = [
    ...(def ? [{ id: def.id, icon: Icon.network, sub: 'AC power flow on the grid reconstructed from public data', run: () => open(def.id, 'ac') }] : []),
    ...cases.filter((c) => c.quick && c.id !== def?.id).map((c) => ({ id: c.id, icon: Icon.solve, sub: c.quick!, run: () => open(c.id, 'ac') })),
  ].slice(0, 2)
  const clauses = welcomeParts.all().map((w) => w.clause).filter(Boolean)
  return (
    <div class="modal" role="presentation" onClick={() => S.closeWelcome()}>
      <div class="modal-card welcome" role="dialog" aria-modal="true" aria-labelledby="welcome-h" tabIndex={-1} ref={ref} onClick={(e) => e.stopPropagation()}>
        <header class="welcome-h">
          <Mark />
          <div>
            <h2 id="welcome-h">Chat LMP</h2>
            <p>A local-first power-flow studio. Solve AC and DC power flow, switch outages, trace transfers, rank N-1 contingencies
              and price congestion with a DC-OPF on real-geography grids{clauses.map((c) => `, ${c}`).join('')}. Agents
              drive the same tools from the {agent && <><code>{agent.command}</code> </>}CLI and MCP server. Public data only, all on this machine.</p>
          </div>
          <button class="icon-btn sm" aria-label="Close" title="Close (Esc)" onClick={() => S.closeWelcome()}><Icon.close size={16} /></button>
        </header>
        {welcomeParts.all().map((w) => w.Section && <w.Section key={w.id} hasDefault={!!def} />)}
        <section class="welcome-sec">
          <h3>Start here</h3>
          <div class="quick">
            {quick.map((q) => {
              const c = info(q.id)
              return (
                <button class="quick-btn" disabled={!c?.available} title={c && !c.available ? c.reason : undefined} onClick={q.run}>
                  <q.icon size={20} /><span><b>{c?.title ?? q.id}</b><small>{c && !c.available ? 'Not built yet' : q.sub}</small></span>
                </button>
              )
            })}
            <button class="quick-btn" onClick={() => { S.closeWelcome(); S.openCaseDialog.value = {} }}>
              <Icon.upload size={20} /><span><b>Open case…</b><small>Import your model (PSS/E, CIM, MATPOWER, PowerWorld or PyPSA); it stays on this machine</small></span>
            </button>
            {allPages().map((p) => (
              <button class="quick-btn" onClick={() => go(p.id)}><p.icon size={20} /><span><b>{p.title}</b><small>{p.description}</small></span><Kbd>{p.key.toUpperCase()}</Kbd></button>
            ))}
            <button class="quick-btn agents" onClick={() => { S.closeWelcome(); A.connectAgent() }}>
              <Icon.agent size={20} /><span><b>{AGENTS.title}</b><small>{AGENTS.description}</small></span>
            </button>
            <button class="quick-btn" onClick={() => { S.closeWelcome(); S.helpOpen.value = true }}>
              <Icon.keyboard size={20} /><span><b>Keyboard shortcuts</b><small>Every key, by group</small></span><Kbd>?</Kbd>
            </button>
          </div>
        </section>
        <section class="welcome-sec">
          <h3>Cases</h3>
          {S.bootError.value ? <ErrorState title="The case list could not be loaded" message={S.bootError.value} onRetry={() => A.boot()} />
            : !cases.length ? <Loading>Fetching the case list…</Loading>
            : (
              <ul class="case-list">
                {cases.map((c) => {
                  const here = c.id === S.caseId.value && !!S.network.value
                  return (
                    <li>
                      <button class={`case-item ${here ? 'on' : ''}`} disabled={!c.available} aria-current={here || undefined} onClick={() => open(c.id)}>
                        <b>{c.title}{c.default && <small> · default</small>}{here && <small> · open</small>}</b>
                        <span>{c.available ? c.description : c.reason || 'Not built yet.'}</span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
        </section>
        <footer class="welcome-f">
          <span class="muted">The logo brings this back, as does <Kbd>/</Kbd> then “Welcome”.</span>
          <button class="btn primary" onClick={() => S.closeWelcome()}>Go to the studio</button>
        </footer>
      </div>
    </div>
  )
}

// The keyboard map: every key the app handles, by group. Tools the open case does not offer are dimmed.
function Help() {
  const ref = useRef<HTMLDivElement>(null)
  useModal(ref, S.helpOpen.value, () => (S.helpOpen.value = false))
  if (!S.helpOpen.value) return null
  const here = new Set(allTools().map((t) => t.id))
  const groups: [string, [string, string, boolean?][]][] = [
    ['Navigation', [
      ...views().map((v) => [v.key.toUpperCase(), v.title] as [string, string]),
      ['/', 'Find a substation, branch, case or command'], ['?', 'This keyboard map'], ['Esc', 'Close a dialog; clear the selection or a pick'],
    ]],
    ['Tools', everyTool().map((t) => [t.key.toUpperCase(), here.has(t.id) ? t.title : `${t.title} · ${t.needs}`, !here.has(t.id)] as [string, string, boolean])],
    ['Solve and edit', [['A', 'Solve AC (Newton-Raphson)'], ['D', 'Solve DC'], ['Enter', 'Re-solve'], [`${MOD}Z`, 'Undo'], [`⇧${MOD}Z`, 'Redo']]],
    ...((): [string, [string, string][]][] => {
      const t = getTool(S.activeTool.value)
      return t?.keys?.length && here.has(t.id) ? [[`${t.title} (while it is open)`, t.keys]] : []
    })(),
    ['View', [
      ['F', 'Pause / resume the flow animation'], ['0', 'Fit the whole network'], ['K', 'Cycle the line colouring'], ['V', 'Cycle the contour'],
      ['[', 'Show / hide the tool panel'], [']', 'Close the inspector'], ['Y', 'Next theme'], ['M', 'Light / dark / auto'],
    ]],
  ]
  return (
    <div class="modal" role="presentation" onClick={() => (S.helpOpen.value = false)}>
      <div class="modal-card keymap" role="dialog" aria-modal="true" aria-labelledby="keymap-h" tabIndex={-1} ref={ref} onClick={(e) => e.stopPropagation()}>
        <header class="panel-h"><h2 id="keymap-h">Keyboard shortcuts</h2><button class="icon-btn sm" aria-label="Close" title="Close (Esc)" onClick={() => (S.helpOpen.value = false)}><Icon.close size={16} /></button></header>
        <div class="keymap-grid">
          {groups.map(([title, rows]) => (
            <section>
              <h3>{title}</h3>
              <dl class="keys">{rows.map(([k, v, off]) => <><dt class={off ? 'off' : ''}><Kbd>{k}</Kbd></dt><dd class={off ? 'off' : ''}>{v}</dd></>)}</dl>
            </section>
          ))}
        </div>
        <p class="hint keymap-f">In the find box, <Kbd>↑</Kbd> <Kbd>↓</Kbd> move and <Kbd>Enter</Kbd> goes. On the {allPages().map((p) => p.title).join(', ')} pages
          the navigation keys, <Kbd>/</Kbd>, <Kbd>Y</Kbd> and <Kbd>M</Kbd> apply.</p>
      </div>
    </div>
  )
}

type Hit = { kind: 'sub' | 'branch'; id: number; label: string; sub: string } | { kind: 'cmd'; label: string; sub: string; key?: string; run: () => void }

// What the palette offers besides the network search: the views, the other cases, the welcome view, themes.
function commands(): Extract<Hit, { kind: 'cmd' }>[] {
  const cmd = (label: string, sub: string, run: () => void, key?: string) => ({ kind: 'cmd' as const, label, sub, run, key })
  const modes = ['light', 'dark', 'auto'] as const
  return [
    ...views().map((v) => cmd(v.title, v.description, () => setView(v.id), v.key.toUpperCase())),
    ...(S.network.value ? allTools().map((t) => cmd(t.title, 'tool', () => { setView('network'); openTool(t.id) }, t.key.toUpperCase())) : []),
    cmd(AGENTS.title, AGENTS.description, () => A.connectAgent()),
    ...(S.editable.value
      ? [cmd('Edit list', 'Review, remove or put back your edits', () => { setView('network'); S.editsOpen.value = true }),
        cmd('Hand this session to an agent', 'Save it as a snapshot an agent can pick up', () => A.handOff())] : []),
    // the Δ colouring's way in for a search on "compare" (its one name, "Δ since last edit", is in the Lines control)
    ...(S.network.value ? [cmd('Compare with the last edit (Δ colouring)', 'How each line’s flow changed with the last edit',
      () => { setView('network'); S.colorMode.value = 'delta' })] : []),
    ...S.cases.value.filter((c) => c.available && c.id !== S.caseId.value).map((c) => cmd(`Open ${c.title}`, 'case', () => { setView('network'); A.openCase(c.id) })),
    cmd('Open case…', 'Import a model from this machine; earlier uploads', () => (S.openCaseDialog.value = {})),
    cmd('Welcome', 'What Chat LMP is, the cases, quick actions', () => (S.welcomeOpen.value = true)),
    cmd('Keyboard shortcuts', 'Every key, by group', () => (S.helpOpen.value = true), '?'),
    ...THEMES.map((t) => cmd(`Theme: ${t.name}`, t.blurb, () => S.setTheme(t.id))),
    cmd('Light / dark / auto', `now ${S.modePref.value}`, () => S.setModePref(modes[(modes.indexOf(S.modePref.value) + 1) % 3]), 'M'),
  ]
}

function Palette() {
  const open = S.paletteOpen.value
  const [q, setQ] = useState('')
  const [i, setI] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const card = useRef<HTMLDivElement>(null)
  // focus goes to the input before the next keystroke (autofocus only fires once per document)
  useModal(card, open, () => { S.paletteOpen.value = false; setQ(''); setI(0) }, input)
  const net = S.network.value
  const tp = S.topo.value
  const results = useMemo(() => {
    const s = q.trim().toLowerCase()
    const cmds = commands().filter((c) => !s || c.label.toLowerCase().includes(s))
    const out: Hit[] = s ? cmds.slice(0, 6) : cmds
    if (!net || !tp || !s) return out
    for (const sub of tp.subs) {
      if (sub.name.toLowerCase().includes(s) || sub.buses.some((b) => String(net.buses.id[b]) === s)) out.push({ kind: 'sub', id: sub.idx, label: sub.name, sub: `substation · ${F.kv(sub.kv)}` })
      if (out.length > 30) break
    }
    for (const k of tp.drawn) {
      if (out.length > 60) break
      const n = S.branchName(k)
      if (n.toLowerCase().includes(s)) out.push({ kind: 'branch', id: k, label: n, sub: `${net.branches.kind[k] === 't' ? 'transformer' : 'line'} · ${F.kv(net.branches.kv[k])}` })
    }
    return out
  }, [q, net, tp, open, S.cases.value, S.caseId.value, S.modePref.value])
  if (!open) return null
  const close = () => { S.paletteOpen.value = false; setQ(''); setI(0) }
  const go = (r: Hit) => {
    close()
    if (r.kind === 'cmd') { r.run(); return }
    setView('network')
    S.selection.value = { kind: r.kind, id: r.id } as S.Selection
    S.inspectorOpen.value = true
    if (r.kind === 'sub') flyToSub(r.id)
    else flyToBranches([r.id])
  }
  return (
    <div class="modal top" role="presentation" onClick={close}>
      <div class="palette" role="dialog" aria-modal="true" aria-label="Find" tabIndex={-1} ref={card} onClick={(e) => e.stopPropagation()}>
        <div class="palette-in"><Icon.search size={16} />
          <input ref={input} aria-label="Find" placeholder={net ? 'Find a substation, bus number, branch or command…' : 'Find a command…'} value={q}
            role="combobox" aria-expanded="true" aria-controls="palette-list" aria-activedescendant={results[i] ? `pal-${i}` : undefined}
            onInput={(e) => { setQ((e.target as HTMLInputElement).value); setI(0) }}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown') { setI(Math.min(i + 1, results.length - 1)); e.preventDefault() }
              if (e.key === 'ArrowUp') { setI(Math.max(i - 1, 0)); e.preventDefault() }
              if (e.key === 'Enter' && results[i]) go(results[i])
              if (e.key === 'Escape') close()
            }} />
        </div>
        <ul id="palette-list" role="listbox">
          {results.map((r, j) => (
            <li id={`pal-${j}`} role="option" aria-selected={j === i} class={j === i ? 'on' : ''} onMouseEnter={() => setI(j)} onClick={() => go(r)}>
              <b>{r.label}</b><small>{r.sub}{r.kind === 'cmd' && r.key && <Kbd>{r.key}</Kbd>}</small>
            </li>
          ))}
          {q.trim() && !results.length && <li class="none">Nothing matches “{q.trim()}”.</li>}
        </ul>
      </div>
    </div>
  )
}

// ---- keyboard ---------------------------------------------------------------------------------------
function useKeys() {
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement).tagName
      if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return
      const k = e.key
      // a focused button or link takes Enter and Space itself
      if ((k === 'Enter' || k === ' ') && (tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY')) return
      // dialogs own the keyboard: their Esc goes to their own close (ui/modal.ts); the keymap also toggles on ?
      if (S.welcomeOpen.value || S.openCaseDialog.value || S.copyFallback.value) return
      if (S.helpOpen.value && k !== 'Escape' && k !== '?') return
      const mod = e.metaKey || e.ctrlKey
      if (mod && !onPage() && k.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? A.redo() : A.undo(); return }
      if (mod && !onPage() && k.toLowerCase() === 'y') { e.preventDefault(); A.redo(); return }
      if (mod || e.altKey) return
      if (!onPage() && liveTool()?.onKey?.(e)) return
      if (pageKey(k)) return
      const tool = allTools().find((t) => t.key === k.toLowerCase())
      if (tool && k.length === 1) { activate(tool.id); return }
      switch (k) {
        case 'Escape': S.selection.value = null; S.helpOpen.value = false; S.paletteOpen.value = false; S.pickTarget.value = null; S.themeMenuOpen.value = false; S.editsOpen.value = false; break
        case 'Enter': A.solve(); break
        case 'd': case 'D': A.solve('dc'); break
        case 'a': case 'A': A.solve('ac'); break
        case 'f': case 'F': S.animate.value = !S.animate.value; break
        case '[': S.panelOpen.value = !S.panelOpen.value; break
        case ']': S.inspectorOpen.value = !S.inspectorOpen.value; if (!S.inspectorOpen.value) S.selection.value = null; break
        case '/': e.preventDefault(); S.paletteOpen.value = true; break
        case '0': fitAll(); break
        case '?': S.helpOpen.value = !S.helpOpen.value; break
        case 'v': case 'V': {
          const order: S.ContourMode[] = S.caseKind.value?.contours ?? ['none', 'voltage', 'angle', 'lmp']
          let n = order[(order.indexOf(S.contour.value) + 1) % order.length]
          if (n === 'voltage' && S.result.value?.mode !== 'ac') n = 'angle'
          if (n === 'lmp' && !S.busValues.value) n = 'none'
          S.contour.value = n
          break
        }
        case 'k': case 'K': {
          const order = lineColourings(S.network.value).map((c) => c.id)
          S.colorMode.value = order[(order.indexOf(S.colorMode.value) + 1) % order.length]
          break
        }
        case 'y': case 'Y': {
          const i = THEMES.findIndex((t) => t.id === S.themeId.value)
          S.setTheme(THEMES[(i + 1) % THEMES.length].id)
          break
        }
        case 'm': case 'M': {
          const order = ['light', 'dark', 'auto'] as const
          S.setModePref(order[(order.indexOf(S.modePref.value) + 1) % 3])
          break
        }
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [])
}

export function App() {
  useKeys()
  const pick = S.pickTarget.value
  return (
    <div class={`app ${S.panelOpen.value ? 'panel-open' : ''} ${S.selection.value ? 'insp-open' : ''} ${S.network.value?.case.geo === false ? 'schematic' : ''}`}>
      <TopBar />
      <CaseNotice />
      {onPage() ? <PageHost /> : <>
        {S.network.value && <><Rail /><ToolPanel /><Inspector /><EditsDrawer /><Legend /><Tooltip /></>}
        <CaseStatus />
        {pick && <div class="pick-banner">Click a substation to set the transfer {pick} · <Kbd>Esc</Kbd> to cancel</div>}
      </>}
      <Toasts />
      <Palette />
      <Help />
      <Welcome />
      <OpenCaseDialog />
      <CopyDialog />
    </div>
  )
}
