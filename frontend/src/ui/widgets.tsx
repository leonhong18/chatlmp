// Small shared building blocks for panels.
import type { ComponentChildren } from 'preact'

export function Section(props: { title: string; aside?: ComponentChildren; children: ComponentChildren }) {
  return (
    <section class="sec">
      <header class="sec-h"><h3>{props.title}</h3>{props.aside && <span class="sec-aside">{props.aside}</span>}</header>
      {props.children}
    </section>
  )
}

export function Stat(props: { label: string; value: ComponentChildren; unit?: string; tone?: 'warn' | 'ok' | 'hot' | '' }) {
  return (
    <div class={`stat ${props.tone || ''}`}>
      <span class="stat-l">{props.label}</span>
      <span class="stat-v">{props.value}{props.unit && <small>{props.unit}</small>}</span>
    </div>
  )
}

// A radio group: one tab stop (the chosen option), the arrow keys move the choice and the focus along it.
const STEP: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }

export function Seg<T extends string>(props: { value: T; options: { id: T; label: string; title?: string; disabled?: boolean }[]; onChange: (v: T) => void; small?: boolean; label?: string }) {
  const live = props.options.filter((o) => !o.disabled)
  const stop = live.some((o) => o.id === props.value) ? props.value : live[0]?.id
  const key = (e: KeyboardEvent, from: T) => {
    const d = STEP[e.key]
    if (!d || !live.length) return
    e.preventDefault()
    e.stopPropagation() // the app's own keys never see it
    const i = live.findIndex((o) => o.id === from)
    const next = live[(i + d + live.length) % live.length].id
    const group = (e.currentTarget as HTMLElement).parentElement
    props.onChange(next)
    requestAnimationFrame(() => group?.querySelector<HTMLElement>(`[data-id="${CSS.escape(next)}"]`)?.focus())
  }
  return (
    <div class={`seg ${props.small ? 'seg-sm' : ''}`} role="radiogroup" aria-label={props.label}>
      {props.options.map((o) => (
        <button type="button" role="radio" aria-checked={props.value === o.id} data-id={o.id} title={o.title} tabIndex={o.id === stop ? 0 : -1}
          disabled={o.disabled} onClick={() => props.onChange(o.id)} onKeyDown={(e) => key(e, o.id)}>{o.label}</button>
      ))}
    </div>
  )
}

/** A table row (or other non-button element) that acts on click: focusable, and Enter or Space act as a click. */
export function rowAction(fn: () => void) {
  return {
    tabIndex: 0, onClick: fn,
    onKeyDown: (e: KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); fn() } },
  }
}

export function Kbd(props: { children: ComponentChildren }) {
  return <kbd class="kbd">{props.children}</kbd>
}

export function Empty(props: { children: ComponentChildren }) {
  return <p class="empty">{props.children}</p>
}

// What a tool panel shows before it has a result on the open network: one line and the action that gets one.
export function EmptyState(props: { children: ComponentChildren; action?: { label: ComponentChildren; onClick: () => void; disabled?: boolean; title?: string } }) {
  const a = props.action
  return (
    <div class="empty-state">
      <p>{props.children}</p>
      {a && <button class="btn primary sm empty-next" disabled={a.disabled} title={a.title} onClick={a.onClick}>{a.label}</button>}
    </div>
  )
}

// Something is on its way (a case, a forecast, a backtest): a spinner and what it is waiting for.
export function Loading(props: { children: ComponentChildren }) {
  return <p class="loading" role="status"><span class="spin" />{props.children}</p>
}

// A request failed: what failed, the server's message, how to fix it, and a retry.
export function ErrorState(props: { title: string; message?: string | null; hint?: ComponentChildren; onRetry?: () => void; children?: ComponentChildren }) {
  return (
    <div class="error-state" role="alert">
      <b>{props.title}</b>
      {props.message && <p class="error-msg">{props.message}</p>}
      {props.hint && <p class="hint">{props.hint}</p>}
      <div class="error-actions">
        {props.onRetry && <button class="btn primary" onClick={props.onRetry}>Retry</button>}
        {props.children}
      </div>
    </div>
  )
}

export function Bar(props: { value: number; max?: number; tone?: string }) {
  const w = Math.max(0, Math.min(100, (props.value / (props.max ?? 100)) * 100))
  return <span class="bar"><i style={{ width: `${w}%`, background: props.tone }} /></span>
}

export function Slider(props: { label: string; value: number; min: number; max: number; step: number; format: (v: number) => string; onCommit: (v: number) => void; onInput?: (v: number) => void }) {
  return (
    <label class="slider">
      <span class="slider-l">{props.label}<b>{props.format(props.value)}</b></span>
      <input type="range" min={props.min} max={props.max} step={props.step} value={props.value}
        onInput={(e) => props.onInput?.(Number((e.target as HTMLInputElement).value))}
        onChange={(e) => props.onCommit(Number((e.target as HTMLInputElement).value))} />
    </label>
  )
}
