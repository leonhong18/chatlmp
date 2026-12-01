// A small SVG chart for hourly series: 2px lines, an optional uncertainty band, a hairline grid, a crosshair
// and tooltip on hover, and end labels when they do not collide. Colours come from themes.ts (CHART for
// series, the mode's ui tokens for ink, grid and surfaces).
import type { ComponentChildren } from 'preact'
import { useEffect, useRef, useState } from 'preact/hooks'
import * as S from '../store'
import { CHART, theme } from '../themes/themes'

export function useColors() {
  const t = theme(S.themeId.value)
  const m = t.modes[S.mode.value]
  const c = CHART[t.id][S.mode.value]
  return { series: c.series, fg: m.ui.fg, muted: m.ui.muted, rule: m.ui.rule, ground: m.ui.ground, panel: m.ui.panel }
}

export interface Line {
  id: string
  label: string
  color: string
  values: (number | null)[]
  dash?: boolean
  dots?: boolean
  weight?: number
}

function useWidth<T extends HTMLElement>(): [preact.RefObject<T | null>, number] {
  const ref = useRef<T>(null)
  const [w, setW] = useState(600)
  useEffect(() => {
    if (!ref.current) return
    const ro = new ResizeObserver((e) => setW(Math.max(240, Math.floor(e[0].contentRect.width))))
    ro.observe(ref.current)
    return () => ro.disconnect()
  }, [])
  return [ref, w]
}

export function niceTicks(lo: number, hi: number, n = 5): number[] {
  if (!isFinite(lo) || !isFinite(hi)) return [0]
  if (hi - lo < 1e-9) { lo -= 1; hi += 1 }
  const raw = (hi - lo) / n
  const p = Math.pow(10, Math.floor(Math.log10(raw)))
  const step = [1, 2, 2.5, 5, 10].map((k) => k * p).find((s) => s >= raw) || raw
  const out: number[] = []
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(+v.toFixed(10))
  return out
}

export function HourChart(props: {
  lines: Line[]
  band?: { lo: (number | null)[]; hi: (number | null)[]; color: string; label: string }
  height?: number
  fmt: (v: number) => string
  tickFmt?: (v: number) => string
  xLabels?: string[]
  tickEvery?: number // label every k-th hour (default: all up to 24, else every other)
  xTicks?: string[] // short axis labels (default: xLabels, which the tooltip shows in full)
  selected?: number | null
  onSelect?: (i: number) => void
  zero?: boolean
  ariaLabel: string
  endLabels?: boolean
}) {
  const col = useColors()
  const [ref, W] = useWidth<HTMLDivElement>()
  const [hover, setHover] = useState<number | null>(null)
  const [cursor, setCursor] = useState<number | null>(null) // the keyboard's pick, when the page does not pass `selected`
  const [focused, setFocused] = useState(false)
  const H = props.height ?? 260
  const n = props.lines[0]?.values.length ?? 24
  const xl = props.xLabels ?? Array.from({ length: n }, (_, i) => String(i + 1))
  const endW = props.endLabels === false ? 12 : 92
  const M = { l: 46, r: endW, t: 10, b: 26 }
  const iw = W - M.l - M.r
  const ih = H - M.t - M.b
  const vals: number[] = []
  for (const l of props.lines) for (const v of l.values) if (v != null && isFinite(v)) vals.push(v)
  if (props.band) for (const arr of [props.band.lo, props.band.hi]) for (const v of arr) if (v != null && isFinite(v)) vals.push(v)
  let lo = Math.min(...vals), hi = Math.max(...vals)
  if (props.zero) lo = Math.min(0, lo)
  const ticks = niceTicks(lo, hi)
  lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1])
  const x = (i: number) => M.l + (n === 1 ? iw / 2 : (i / (n - 1)) * iw)
  const y = (v: number) => M.t + ih - ((v - lo) / (hi - lo || 1)) * ih
  const path = (v: (number | null)[]) => {
    let d = ''
    let pen = false
    v.forEach((p, i) => {
      if (p == null || !isFinite(p)) { pen = false; return }
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(p).toFixed(1)}`
      pen = true
    })
    return d
  }
  let bandPath = ''
  if (props.band) {
    const { lo: bl, hi: bh } = props.band
    const ok = bl.map((v, i) => v != null && bh[i] != null)
    const idx = ok.map((o, i) => (o ? i : -1)).filter((i) => i >= 0)
    if (idx.length) bandPath = `M${idx.map((i) => `${x(i).toFixed(1)},${y(bh[i]!).toFixed(1)}`).join('L')}L${idx.slice().reverse().map((i) => `${x(i).toFixed(1)},${y(bl[i]!).toFixed(1)}`).join('L')}Z`
  }
  // End labels: one per line at its last value, dropped when two would sit closer than 13px.
  const ends: { y: number; l: Line; v: number }[] = []
  if (props.endLabels !== false) {
    const cand = props.lines.map((l) => {
      let j = l.values.length - 1
      while (j >= 0 && (l.values[j] == null || !isFinite(l.values[j]!))) j--
      return j >= 0 ? { y: y(l.values[j]!), l, v: l.values[j]! } : null
    }).filter(Boolean) as { y: number; l: Line; v: number }[]
    cand.sort((a, b) => a.y - b.y)
    for (const c of cand) if (!ends.some((e) => Math.abs(e.y - c.y) < 13)) ends.push(c)
  }
  const onMove = (e: MouseEvent) => {
    const r = (e.currentTarget as SVGElement).getBoundingClientRect()
    const px = e.clientX - r.left
    const i = Math.round(((px - M.l) / (iw || 1)) * (n - 1))
    setHover(i >= 0 && i < n ? i : null)
  }
  // A chart that picks an interval is a slider for the keyboard: it takes focus, arrows move the pick (Home and End jump
  // to the ends, Page Up and Down by a day), and while focused the tooltip shows the picked interval as hover would.
  // Without `selected` the chart keeps its own cursor. The keys it handles stop here (a tool's arrows would step twice).
  const pickable = !!props.onSelect
  const at = props.selected ?? cursor
  const hi_ = hover ?? (focused && at != null && at < n ? at : null)
  const sel = props.selected ?? null
  const onKey = (e: KeyboardEvent) => {
    const page = n > 48 ? 24 : 6
    const from = at ?? -1
    const to = e.key === 'ArrowRight' || e.key === 'ArrowUp' ? from + 1 : e.key === 'ArrowLeft' || e.key === 'ArrowDown' ? (at ?? n) - 1
      : e.key === 'PageUp' ? from + page : e.key === 'PageDown' ? (at ?? n) - page : e.key === 'Home' ? 0 : e.key === 'End' ? n - 1 : null
    if (to == null || !n) return
    e.preventDefault()
    e.stopPropagation()
    const i = Math.max(0, Math.min(n - 1, to))
    setCursor(i)
    props.onSelect!(i)
  }
  const label = (i: number) => (props.xLabels ? xl[i] : `Hour ending ${i + 1}`)
  const slider = pickable ? { role: 'slider' as const, tabindex: 0, 'aria-valuemin': 1, 'aria-valuemax': n, 'aria-valuenow': at != null ? at + 1 : undefined,
    'aria-valuetext': at != null && at < n ? label(at) : undefined, 'aria-orientation': 'horizontal' as const, onKeyDown: onKey,
    onFocus: () => setFocused(true), onBlur: () => setFocused(false) } : { role: 'img' as const }
  return (
    <div class="hchart" ref={ref}>
      <svg width={W} height={H} {...slider} aria-label={props.ariaLabel} onMouseMove={onMove} onMouseLeave={() => setHover(null)}
        onClick={() => { if (hi_ != null) { setCursor(hi_); props.onSelect?.(hi_) } }} style={{ cursor: props.onSelect ? 'pointer' : 'default' }}>
        {ticks.map((t) => (
          <g>
            <line x1={M.l} x2={M.l + iw} y1={y(t)} y2={y(t)} stroke={col.rule} stroke-width={1} />
            <text x={M.l - 7} y={y(t) + 3.5} text-anchor="end" class="hc-tick">{(props.tickFmt ?? props.fmt)(t)}</text>
          </g>
        ))}
        {xl.map((l, i) => (props.tickEvery ? i % props.tickEvery === 0 : (n <= 24 || i % 2 === 0)) && (
          <text x={x(i)} y={H - 8} text-anchor="middle" class="hc-tick">{props.xTicks?.[i] ?? l}</text>
        ))}
        {sel != null && <rect x={x(sel) - Math.max(4, iw / (n - 1) / 2)} y={M.t} width={Math.max(8, iw / (n - 1))} height={ih} fill={col.fg} opacity={0.07} />}
        {bandPath && <path d={bandPath} fill={props.band!.color} opacity={0.16} />}
        {props.lines.map((l) => (
          <path d={path(l.values)} fill="none" stroke={l.color} stroke-width={l.weight ?? 2} stroke-linejoin="round" stroke-linecap="round"
            stroke-dasharray={l.dash ? '5 4' : undefined} />
        ))}
        {props.lines.filter((l) => l.dots).map((l) => l.values.map((v, i) => v != null && isFinite(v) && (
          <circle cx={x(i)} cy={y(v)} r={3} fill={l.color} stroke={col.ground} stroke-width={1.5} />
        )))}
        {hi_ != null && <line x1={x(hi_)} x2={x(hi_)} y1={M.t} y2={M.t + ih} stroke={col.muted} stroke-width={1} />}
        {hi_ != null && props.lines.map((l) => {
          const v = l.values[hi_]
          return v != null && isFinite(v) && <circle cx={x(hi_)} cy={y(v)} r={4} fill={l.color} stroke={col.ground} stroke-width={2} />
        })}
        {ends.map((e) => (
          <g>
            <line x1={M.l + iw + 4} x2={M.l + iw + 12} y1={e.y} y2={e.y} stroke={e.l.color} stroke-width={2} stroke-dasharray={e.l.dash ? '3 2' : undefined} />
            <text x={M.l + iw + 16} y={e.y + 3.5} class="hc-end">{e.l.label}</text>
          </g>
        ))}
      </svg>
      {hi_ != null && (
        <div class="hc-tip" style={{ left: `${Math.min(x(hi_) + 14, W - 210)}px`, top: '8px' }}>
          <b>{label(hi_)}</b>
          {props.band && props.band.lo[hi_] != null && (
            <span><i class="band" style={{ background: props.band.color }} />{props.band.label}<em>{props.fmt(props.band.lo[hi_]!)} – {props.fmt(props.band.hi[hi_]!)}</em></span>
          )}
          {props.lines.map((l) => l.values[hi_] != null && (
            <span><i style={{ background: l.color }} class={l.dash ? 'dash' : ''} />{l.label}<em>{props.fmt(l.values[hi_]!)}</em></span>
          ))}
        </div>
      )}
    </div>
  )
}

export function Legend(props: { items: { label: string; color: string; dash?: boolean; band?: boolean }[] }) {
  return (
    <div class="hc-legend">
      {props.items.map((i) => (
        <span><i class={i.band ? 'band' : i.dash ? 'dash' : ''} style={{ background: i.band ? i.color : undefined, borderColor: i.color, color: i.color }} />{i.label}</span>
      ))}
    </div>
  )
}

export function Card(props: { title: string; aside?: ComponentChildren; children: ComponentChildren; class?: string }) {
  return (
    <section class={`pcard ${props.class || ''}`}>
      <header class="pcard-h"><h3>{props.title}</h3>{props.aside && <span class="pcard-aside">{props.aside}</span>}</header>
      {props.children}
    </section>
  )
}
