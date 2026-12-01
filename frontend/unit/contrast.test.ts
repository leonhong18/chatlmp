// Contrast: muted text (ui.muted: secondary numbers, labels, inline code in a muted line) reads at WCAG AA,
// 4.5:1, in every theme and mode, on each surface it sits on: the ground, the panel, inline code's tint (the ink at 8%,
// app.css `code`) and a picked row's tint (the accent at 12%, pages.css `.ptbl tr.on td`), each over the ground and
// over the panel.
import assert from 'node:assert/strict'
import { contrast, mix, THEMES } from '../src/themes/themes'

// an rgba() panel over the ground, as the browser composes it (themes/tokens.ts does the same)
function solid(c: string, ground: string) {
  const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)/)
  if (!m) return c
  return mix(ground, '#' + [m[1], m[2], m[3]].map((x) => Number(x).toString(16).padStart(2, '0')).join(''), Number(m[4]))
}

export function test_muted_text_reads_at_4_5_to_1_on_every_surface() {
  const low: string[] = []
  for (const t of THEMES) {
    for (const mode of ['light', 'dark'] as const) {
      const u = t.modes[mode].ui
      const panel = solid(u.panel, u.ground)
      const surfaces: Record<string, string> = {}
      for (const [name, base] of [['ground', u.ground], ['panel', panel]]) {
        surfaces[name] = base
        surfaces[`code on the ${name}`] = mix(base, u.fg, 0.08)
        surfaces[`picked row on the ${name}`] = mix(base, u.accent, 0.12)
      }
      for (const [name, bg] of Object.entries(surfaces)) {
        const r = contrast(u.muted, bg)
        if (r < 4.5) low.push(`${t.id} ${mode}: muted ${u.muted} on ${name} ${bg} = ${r.toFixed(2)}`)
      }
    }
  }
  assert.deepEqual(low, [], low.join('; '))
}
