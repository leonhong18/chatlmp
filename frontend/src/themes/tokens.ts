// CSS custom properties for the interface chrome, set on <html> from the active theme and mode.
import { mix, readable, theme, tierColors, type Mode, type ThemeId } from './themes'

export function applyTokens(id: ThemeId, mode: Mode) {
  const t = theme(id)
  const u = t.modes[mode].ui
  const d = t.ui
  const g = t.modes[mode].grid
  const root = document.documentElement
  root.dataset.theme = id
  root.dataset.mode = mode
  root.style.colorScheme = mode
  const vars: Record<string, string> = {
    '--m-ground': u.ground, '--m-panel': u.panel, '--m-fg': u.fg, '--m-muted': u.muted, '--m-rule': u.rule,
    '--m-accent': u.accent, '--m-on-accent': u.onAccent, '--m-border': u.border, '--m-shadow': u.shadow,
    '--m-glow': u.glow || 'transparent', '--m-glow-line': u.glowLine || 'transparent', '--m-icon-filter': u.iconFilter,
    '--m-hdr-bg': u.hdrBg || u.panel, '--m-hdr-fg': u.hdrFg || u.fg, '--m-hdr-sub': u.hdrSub || u.muted,
    '--m-display': d.display, '--m-body': d.body, '--m-data': d.data, '--m-title-track': d.titleTrack,
    '--m-title-case': d.titleCase, '--m-title-weight': d.titleWeight, '--m-h3': d.h3, '--m-h3-track': d.h3Track,
    '--m-radius': d.radius, '--m-check-radius': d.checkRadius, '--m-blur': d.blur,
    '--g-warn': g.load[4], '--g-hot': g.load[5], '--g-ok': g.load[1], '--g-hl': g.hl, '--g-pos': g.pos, '--g-neg': g.neg,
    '--g-flow': g.flow, '--g-out': g.out, '--g-edit': g.edit, '--g-user': g.user,
  }
  // Signal colours as text: the same hues, nudged toward the ink until they pass WCAG AA on the panel
  // (--x-*) and on the top bar, which is inverted in Transit (--xh-*).
  const solid = (c: string) => {
    const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)/)
    if (!m) return c
    const hex = '#' + [m[1], m[2], m[3]].map((x) => Number(x).toString(16).padStart(2, '0')).join('')
    return mix(u.ground, hex, Number(m[4]))
  }
  const panel = solid(u.panel)
  const hdr = solid(u.hdrBg || u.panel)
  vars['--m-panel-solid'] = panel // the panel as it reads over the ground, for surfaces that lie over each other (a phone)
  const sig: Record<string, string> = { warn: g.load[4], hot: g.load[5], ok: g.load[1], hl: g.hl, pos: g.pos, neg: g.neg, edit: g.edit, user: g.user }
  for (const [k, c] of Object.entries(sig)) {
    vars[`--x-${k}`] = readable(c, panel, u.fg)
    vars[`--xh-${k}`] = readable(c, hdr, u.hdrFg || u.fg)
  }
  // the edit count's badge: the edit colour moved toward the ink until the ground-coloured count on it reads at 4.6:1
  vars['--g-edit-badge'] = readable(g.edit, u.ground, u.fg)
  for (const [k, v] of Object.entries(tierColors(g))) { // for an extension's confidence labels (themes.ts tierColors)
    vars[`--t-${k}`] = v
    vars[`--tt-${k}`] = readable(v, panel, u.fg)
  }
  for (const [k, v] of Object.entries(vars)) root.style.setProperty(k, v)
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', u.ground)
}
