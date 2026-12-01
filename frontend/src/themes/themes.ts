// Map themes: Live Wire, Transit and Thermal, each with a light and a dark mode.
//
// Palettes, fonts and interface tokens are ported from the North America Grid map
// (github.com/leonhong18/north-america-grid, overlay/web/src/themes/builder.ts, BSD-3-Clause, same author). Chat LMP adds a `grid`
// block per mode: the ramps for branch loading, bus voltage, prices and sensitivities, and the colours
// of the animated flow, outages and highlights. Every colour on the map comes from here.

export type ThemeId = 'livewire' | 'transit' | 'thermal'
export type Mode = 'light' | 'dark'
export type ModePref = Mode | 'auto'

export interface GridPalette {
  load: string[] // stops at 0, 40, 70, 90, 100, 120 % loading
  volt: string[] // 0.94, 0.97, 1.00, 1.03, 1.06 p.u.
  price: string[] // low → high (relative ramp over the solved LMP range)
  sens: string[] // |sensitivity| 0 → max
  flow: string // particle colour
  flowAlpha: number
  out: string // open (outaged) branches
  hl: string // highlight (selected outage, binding constraint)
  sel: string // selection ring
  busFill: string
  busStroke: string
  pos: string // positive change
  neg: string // negative change
  edit: string // an element the session's edits changed (a derate, an impedance, a unit or load)
  user: string // an element an edit added (the Build tool): a dashed casing on a branch, a ring on its station
}

export interface ModeDef {
  volt: Record<string, string>
  base: Record<string, any>
  label: string
  halo: string
  heat: string[]
  // `muted` reads at 4.5:1 on the ground, the panel and their inline-code and picked-row tints (frontend/unit/contrast.test.ts)
  ui: Record<string, string>
  grid: GridPalette
}

export interface ThemeDef {
  id: ThemeId
  name: string
  blurb: string
  font: { reg: string; bold: string }
  ui: Record<string, string>
  modes: Record<Mode, ModeDef>
  // line width multipliers per class at z5 / z9 / z13 (dist, v69, v115, v230, v345, v500, v765)
  widths: Record<number, number[]>
  glow: boolean
  casing: boolean
}

export const THEMES: ThemeDef[] = [
  {
    id: 'livewire', name: 'Live Wire', blurb: 'Glow on dark, deep inks on light',
    font: { reg: 'lw-reg', bold: 'lw-bold' },
    glow: true, casing: false,
    widths: { 5: [0.4, 0.6, 0.8, 1.0, 1.5, 1.8, 2.0], 9: [0.9, 1.2, 1.6, 2.0, 2.8, 3.2, 3.6], 13: [2, 2.6, 3.2, 4, 5.5, 6, 7] },
    ui: { display: '"Saira", "Arial Narrow", sans-serif', body: '"Saira", "Helvetica Neue", Arial, sans-serif', data: '"IBM Plex Mono", ui-monospace, monospace',
      titleTrack: '0.14em', titleCase: 'uppercase', titleWeight: '700', h3: '600 10.5px/1 "IBM Plex Mono", monospace', h3Track: '0.14em', radius: '10px', checkRadius: '4px', blur: 'blur(10px) saturate(140%)' },
    modes: {
      dark: {
        volt: { dist: '#3F4D70', v69: '#00C2FF', v115: '#4C7DFF', v230: '#A35BFF', v345: '#F23FD0', v500: '#FF4D5E', v765: '#FFB224' },
        base: { water: '#03050A', land: '#101828', border: '#3A4868', state: '#202B45', road: '#17213A', roadMajor: '#1D2944',
          place: '#8A96B4', region: '#4F5C80', placeHalo: '#101828', country: '#9AA6C4', green: '#1F6B5A', waterLabel: '#3A6FA8' },
        heat: ['#1B2A5A', '#3D2C8D', '#8A2BB0', '#E0408A', '#FF8A3D', '#FFE36E'],
        label: '#DCE4F7', halo: '#101828',
        ui: { ground: '#101828', panel: 'rgba(10,15,27,0.84)', fg: '#E6ECFA', muted: '#8590AC', rule: '#1F2944', accent: '#00C2FF', onAccent: '#04121C',
          border: '1px solid #1F2944', shadow: '0 10px 30px rgba(0,0,0,.45)', glow: 'rgba(0,194,255,.55)', glowLine: 'rgba(0,194,255,.18)', iconFilter: 'invert(1) brightness(.9)' },
        grid: { load: ['#2C3B60', '#00C2FF', '#A35BFF', '#F23FD0', '#FF4D5E', '#FFB224'], volt: ['#2E54E0', '#00C2FF', '#3A4868', '#F23FD0', '#FF4D5E'],
          price: ['#2E54E0', '#00C2FF', '#A35BFF', '#F23FD0', '#FFB224'], sens: ['#1F2944', '#3D2C8D', '#8A2BB0', '#E0408A', '#FF8A3D', '#FFE36E'],
          flow: '#E6F7FF', flowAlpha: 0.95, out: '#56607A', hl: '#00FFD5', sel: '#FFFFFF', busFill: '#F4F8FF', busStroke: '#101828', pos: '#FF4D5E', neg: '#00C2FF', edit: '#C6FF4D', user: '#FF9F43' },
      },
      light: {
        volt: { dist: '#9AA3B8', v69: '#0086C3', v115: '#2E54E0', v230: '#7A2FE0', v345: '#C2179F', v500: '#D7263D', v765: '#C26A00' },
        base: { water: '#D9E1EC', land: '#F5F6F9', border: '#8D97AB', state: '#C3CAD6', road: '#E9ECF2', roadMajor: '#DDE2EA',
          place: '#4E5870', region: '#8C95A8', placeHalo: '#F5F6F9', country: '#3B4459', green: '#8FC9A0', waterLabel: '#4F72A6' },
        heat: ['#C9D7F5', '#8FA8F0', '#7A5CE6', '#C2179F', '#E8573D', '#C26A00'],
        label: '#141A2B', halo: '#F5F6F9',
        ui: { ground: '#F5F6F9', panel: 'rgba(255,255,255,0.88)', fg: '#11172A', muted: '#5A647B', rule: '#DDE2EC', accent: '#2E54E0', onAccent: '#FFFFFF',
          border: '1px solid #DDE2EC', shadow: '0 10px 28px rgba(20,30,60,.12)', glow: 'rgba(46,84,224,.25)', glowLine: 'rgba(46,84,224,.10)', iconFilter: 'none' },
        grid: { load: ['#B4BDD2', '#0086C3', '#7A2FE0', '#C2179F', '#D7263D', '#C26A00'], volt: ['#2E54E0', '#0086C3', '#C3CAD6', '#C2179F', '#D7263D'],
          price: ['#2E54E0', '#0086C3', '#7A2FE0', '#C2179F', '#C26A00'], sens: ['#DDE2EC', '#8FA8F0', '#7A5CE6', '#C2179F', '#E8573D', '#C26A00'],
          flow: '#0B1220', flowAlpha: 0.85, out: '#A7AEBD', hl: '#00BFA6', sel: '#11172A', busFill: '#FFFFFF', busStroke: '#11172A', pos: '#D7263D', neg: '#0086C3', edit: '#5E8C00', user: '#C2410C' },
      },
    },
  },
  {
    id: 'transit', name: 'Transit', blurb: 'Flat tiered lines, station markers',
    font: { reg: 'tr-semi', bold: 'tr-xbold' },
    glow: false, casing: true,
    widths: { 5: [0.6, 0.8, 1.1, 1.4, 2.0, 2.4, 2.8], 9: [1.2, 1.6, 2.2, 2.8, 4.0, 4.8, 5.6], 13: [2.4, 3.2, 4.4, 5.6, 7.5, 9, 10.5] },
    ui: { display: '"Overpass", "Arial Narrow", sans-serif', body: '"Overpass", "Helvetica Neue", Arial, sans-serif', data: '"Overpass", "Helvetica Neue", Arial, sans-serif',
      titleTrack: '0.01em', titleCase: 'none', titleWeight: '800', h3: '800 11px/1 "Overpass", sans-serif', h3Track: '0.1em', radius: '4px', checkRadius: '99px', blur: 'none' },
    modes: {
      light: {
        volt: { dist: '#AEB5BE', v69: '#9C6B4E', v115: '#00A35C', v230: '#0072CE', v345: '#E5172F', v500: '#FF8200', v765: '#7B2D8E' },
        base: { water: '#CBDDEA', land: '#F1F3F4', border: '#9AA2AC', state: '#C6CBD2', road: '#E2E5E9', roadMajor: '#D8DCE1',
          place: '#2A3038', region: '#8B929C', placeHalo: '#F1F3F4', country: '#2A3038', stateDash: [1, 0], green: '#9CCB9A', waterLabel: '#3A6E9E' },
        heat: ['#FFE9A8', '#FFC14D', '#FF8200', '#E5172F', '#7B2D8E'],
        label: '#14181D', halo: '#FFFFFF',
        ui: { ground: '#F1F3F4', panel: '#FFFFFF', fg: '#14181D', muted: '#565E69', rule: '#E3E6EA', accent: '#14181D', onAccent: '#FFFFFF',
          border: '0', shadow: '0 1px 0 rgba(0,0,0,.06), 0 6px 18px rgba(20,24,29,.10)', hdrBg: '#14181D', hdrFg: '#FFFFFF', hdrSub: '#AEB5BE', iconFilter: 'none' },
        grid: { load: ['#BFC5CC', '#00A35C', '#F2C200', '#FF8200', '#E5172F', '#7B2D8E'], volt: ['#0072CE', '#3A86D4', '#C6CBD2', '#FF8200', '#E5172F'],
          price: ['#0072CE', '#00A35C', '#F2C200', '#FF8200', '#E5172F'], sens: ['#E3E6EA', '#FFE9A8', '#FFC14D', '#FF8200', '#E5172F', '#7B2D8E'],
          flow: '#14181D', flowAlpha: 0.9, out: '#AEB5BE', hl: '#0072CE', sel: '#14181D', busFill: '#FFFFFF', busStroke: '#14181D', pos: '#E5172F', neg: '#0072CE', edit: '#C4167F', user: '#00838F' },
      },
      dark: {
        volt: { dist: '#5B6470', v69: '#B98B6E', v115: '#2BC27A', v230: '#3D9BFF', v345: '#FF4757', v500: '#FFA02E', v765: '#B56BD8' },
        base: { water: '#0B131C', land: '#15181D', border: '#4A535F', state: '#2A3039', road: '#20242B', roadMajor: '#272C34',
          place: '#C9CED6', region: '#5D6672', placeHalo: '#15181D', country: '#C9CED6', stateDash: [1, 0], green: '#2E6B3F', waterLabel: '#4C82B8' },
        heat: ['#3A2F1A', '#8A5A12', '#FFA02E', '#FF4757', '#FFE0A0'],
        label: '#EEF1F4', halo: '#15181D',
        ui: { ground: '#15181D', panel: '#1D2127', fg: '#EEF1F4', muted: '#9EA6B0', rule: '#2C323A', accent: '#EEF1F4', onAccent: '#15181D',
          border: '0', shadow: '0 8px 24px rgba(0,0,0,.4)', hdrBg: '#EEF1F4', hdrFg: '#15181D', hdrSub: '#5B6470', iconFilter: 'invert(1)' },
        grid: { load: ['#3C444F', '#2BC27A', '#FFD23F', '#FFA02E', '#FF4757', '#B56BD8'], volt: ['#3D9BFF', '#4C95DE', '#2A3039', '#FFA02E', '#FF4757'],
          price: ['#3D9BFF', '#2BC27A', '#FFD23F', '#FFA02E', '#FF4757'], sens: ['#2C323A', '#8A5A12', '#FFA02E', '#FF4757', '#FFE0A0', '#FFFFFF'],
          flow: '#EEF1F4', flowAlpha: 0.9, out: '#5B6470', hl: '#3D9BFF', sel: '#EEF1F4', busFill: '#15181D', busStroke: '#EEF1F4', pos: '#FF4757', neg: '#3D9BFF', edit: '#FF6BC1', user: '#2EC4B6' },
      },
    },
  },
  {
    id: 'thermal', name: 'Thermal', blurb: 'Sequential ramp, MW-sized plants',
    font: { reg: 'th-med', bold: 'th-semi' },
    glow: false, casing: false,
    widths: { 5: [0.3, 0.45, 0.65, 0.9, 1.3, 1.6, 1.9], 9: [0.8, 1.1, 1.5, 2.0, 2.9, 3.5, 4.2], 13: [1.6, 2.2, 3.0, 4.0, 5.5, 6.6, 7.8] },
    ui: { display: '"IBM Plex Sans Condensed", "Arial Narrow", sans-serif', body: '"IBM Plex Sans Condensed", "Helvetica Neue", Arial, sans-serif', data: '"IBM Plex Mono", ui-monospace, monospace',
      titleTrack: '0', titleCase: 'none', titleWeight: '600', h3: '500 10.5px/1 "IBM Plex Mono", monospace', h3Track: '0.1em', radius: '2px', checkRadius: '2px', blur: 'none' },
    modes: {
      dark: {
        volt: { dist: '#57337A', v69: '#8C398C', v115: '#C63C8A', v230: '#E7566B', v345: '#FB794A', v500: '#FFB65B', v765: '#FFEE97' },
        base: { water: '#0E0F12', land: '#18191C', border: '#3E4046', state: '#2A2C30', road: '#212226', roadMajor: '#26282C',
          place: '#8D9097', region: '#55585F', placeHalo: '#18191C', country: '#A3A6AD', green: '#3A5A40', waterLabel: '#5F7A96' },
        heat: ['#57337A', '#C63C8A', '#FB794A', '#FFB65B', '#FFEE97'],
        label: '#D5D7DC', halo: '#18191C',
        ui: { ground: '#18191C', panel: 'rgba(24,25,28,0.94)', fg: '#E4E5E8', muted: '#8D9097', rule: '#2C2E33', accent: '#FB794A', onAccent: '#18191C',
          border: '1px solid #2C2E33', shadow: 'none', iconFilter: 'invert(1) brightness(.85)' },
        grid: { load: ['#3A3346', '#57337A', '#C63C8A', '#FB794A', '#FFB65B', '#FFEE97'], volt: ['#36C5D9', '#5F7A96', '#2A2C30', '#FB794A', '#FFB65B'],
          price: ['#36C5D9', '#57337A', '#C63C8A', '#FB794A', '#FFEE97'], sens: ['#2C2E33', '#57337A', '#C63C8A', '#FB794A', '#FFB65B', '#FFEE97'],
          flow: '#FFF4E0', flowAlpha: 0.9, out: '#4A4D55', hl: '#36C5D9', sel: '#FFFFFF', busFill: '#18191C', busStroke: '#E4E5E8', pos: '#FB794A', neg: '#36C5D9', edit: '#9BE15D', user: '#6E9BFF' },
      },
      light: {
        volt: { dist: '#E5D183', v69: '#E8AA4E', v115: '#E87F25', v230: '#D55434', v345: '#B92846', v500: '#7F1959', v765: '#461052' },
        base: { water: '#E0E2E5', land: '#F4F4F2', border: '#AEB0B5', state: '#D3D4D7', road: '#E9E9E7', roadMajor: '#E2E2E0',
          place: '#6B6E75', region: '#A2A5AB', placeHalo: '#F4F4F2', country: '#55585F', green: '#B5C9AE', waterLabel: '#7C93AA' },
        heat: ['#E5D183', '#E87F25', '#B92846', '#7F1959', '#461052'],
        label: '#2A2C31', halo: '#F4F4F2',
        ui: { ground: '#F4F4F2', panel: 'rgba(255,255,255,0.96)', fg: '#1E2024', muted: '#5F6269', rule: '#E2E2E0', accent: '#B92846', onAccent: '#FFFFFF',
          border: '1px solid #DEDEDB', shadow: 'none', iconFilter: 'none' },
        grid: { load: ['#D3CEBF', '#E5D183', '#E87F25', '#D55434', '#B92846', '#461052'], volt: ['#0B8FA3', '#7C93AA', '#D3D4D7', '#E87F25', '#B92846'],
          price: ['#0B8FA3', '#E5D183', '#E87F25', '#B92846', '#461052'], sens: ['#E2E2E0', '#E5D183', '#E87F25', '#B92846', '#7F1959', '#461052'],
          flow: '#2A2C31', flowAlpha: 0.85, out: '#BDBFC4', hl: '#0B8FA3', sel: '#1E2024', busFill: '#FFFFFF', busStroke: '#1E2024', pos: '#B92846', neg: '#0B8FA3', edit: '#2E8B3E', user: '#2F5BD3' },
      },
    },
  },
]

export const DEFAULT_THEME: ThemeId = 'thermal'

export function theme(id: ThemeId): ThemeDef {
  return THEMES.find((t) => t.id === id) || THEMES[2]
}

// Mix two #RRGGBB colours (t = share of b).
export function mix(a: string, b: string, t: number): string {
  const p = (h: string) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16))
  const [x, y] = [p(a), p(b)]
  return '#' + x.map((v, i) => Math.round(v + (y[i] - v) * t).toString(16).padStart(2, '0')).join('')
}

// WCAG 2 contrast ratio of two #RRGGBB colours (1 to 21).
export function contrast(a: string, b: string): number {
  const lum = (h: string) => {
    const [r, g, b_] = hexToRgb(h).map((c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b_
  }
  const [x, y] = [lum(a), lum(b)]
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}

// The colour mixed toward `ink` just far enough to read at `ratio` on `bg` (signal colours used as text).
export function readable(c: string, bg: string, ink: string, ratio = 4.6): string {
  for (let t = 0; t <= 1.001; t += 0.05) {
    const m = mix(c, ink, Math.min(t, 1))
    if (contrast(m, bg) >= ratio) return m
  }
  return ink
}

export function hexToRgb(h: string): [number, number, number] {
  return [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255) as [number, number, number]
}

// Piecewise-linear colour ramp evaluated in JS (legends, contours, inspector chips).
export function rampColor(stops: [number, string][], v: number): string {
  if (!isFinite(v)) return stops[0][1]
  if (v <= stops[0][0]) return stops[0][1]
  for (let i = 1; i < stops.length; i++) {
    if (v <= stops[i][0]) {
      const [a, ca] = stops[i - 1]
      const [b, cb] = stops[i]
      return mix(ca, cb, (v - a) / (b - a || 1))
    }
  }
  return stops[stops.length - 1][1]
}

// Three confidence levels (observed / calibrated / prior, and none), from the mode's palette: the CSS variables
// --t-* and --tt-* (tokens.ts) an extension may colour labels of estimated values with. Nothing in this repository
// uses them, and no case here carries such labels (docs/approximations.md, "Shift-factor confidence tiers").
export function tierColors(g: GridPalette): Record<'observed' | 'calibrated' | 'prior' | 'none', string> {
  return { observed: g.hl, calibrated: g.load[3], prior: g.load[5], none: g.out }
}

export const LOAD_STOPS = [0, 40, 70, 90, 100, 120]
export const VOLT_STOPS = [0.94, 0.97, 1.0, 1.03, 1.06]

// Chart series for the forecasting pages (frontend/src/pages): forecast, second model, baseline, in that
// fixed order. Drawn from each theme's hues and snapped until they pass the dataviz palette checks
// (lightness band, chroma floor, colour-blind separation, contrast) against the mode's panel surface.
// Actuals use the ink (ui.fg) and the de-emphasised baseline uses ui.muted, dashed.
export const CHART: Record<ThemeId, Record<Mode, { series: [string, string, string] }>> = {
  livewire: { dark: { series: ['#0096CC', '#A35BFF', '#D9652E'] }, light: { series: ['#0086C3', '#7A2FE0', '#E8573D'] } },
  transit: { light: { series: ['#0072CE', '#E5172F', '#7B2D8E'] }, dark: { series: ['#2F8CF0', '#E8434F', '#B56BD8'] } },
  thermal: { dark: { series: ['#249DAE', '#D9652E', '#C63C8A'] }, light: { series: ['#0B8FA3', '#B92846', '#D06A1A'] } },
}
