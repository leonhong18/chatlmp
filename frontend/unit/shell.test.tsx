// The shell: the find box's compare command and its wording, the branch inspector on an open branch, the
// contour legends' units, the case header's notice, the Open-case title, the Transit font's middot, no market named
// in the shell, and no style that hides a map's credit.
import assert from 'node:assert/strict'
import appCss from '../src/styles/app.css?raw'
import pagesCss from '../src/styles/pages.css?raw'
import appSrc from '../src/ui/App.tsx?raw'
import type { FakeElement } from './dom'
import { openSmall, state } from './fixtures'
import { byText, fire, mockFetch, mount, settle, text, until } from './helpers'

const LODF = { branch: 0, lodf: [1, -0.4, 0.3, 0.6], radial: false, ms: 0.2, top: [{ branch: 3, label: 'A – D', lodf: 0.6 }] }

async function app(): Promise<FakeElement> {
  mockFetch((r) => (r.path.includes('/lodf/') ? { body: LODF } : { status: 503, body: { detail: 'no server in a unit test' } }))
  await import('../src/tools')
  await import('../src/pages')
  const S = await import('../src/store')
  S.welcomeOpen.value = false
  const { App } = await import('../src/ui/App')
  const root = mount(<App />)
  await settle()
  return root
}

export async function test_the_find_box_offers_compare_and_names_no_command() {
  openSmall()
  const S = await import('../src/store')
  const root = await app()
  assert.ok(S.editable.value, 'a grid case is editable, so the edit list and hand-off are offered')
  S.paletteOpen.value = true
  await settle()
  const rows = root.querySelectorAll('.palette li')
  assert.ok(rows.length > 0, 'the find box lists its commands')
  for (const r of rows) assert.doesNotMatch(text(r), /\bcommand\b|\bCLI\b/i, `"${text(r)}" talks about commands`)
  const cmp = byText(root, '.palette li', /^Compare with the last edit \(Δ colouring\)/)
  assert.ok(cmp, 'a search on "compare" finds the Δ colouring')
  assert.equal(S.colorMode.value, 'loading')
  fire(cmp, 'click')
  await settle()
  assert.equal(S.colorMode.value, 'delta', 'the command switches the lines to the Δ colouring')
}

export async function test_the_lodf_list_hides_while_the_branch_is_open() {
  openSmall()
  const S = await import('../src/store')
  S.selection.value = { kind: 'branch', id: 0 }
  const root = await app()
  await until(() => byText(root, '.inspector h3', /If this branch trips/), 'the LODF list')
  const dd = root.querySelectorAll('.inspector dl.kv dd').map(text)
  assert.ok(dd.includes('A') && dd.includes('B'), 'From and To name the buses')
  assert.ok(!dd.some((d) => d.includes('#')), 'no bus numbers beside the names')
  S.wstate.value = { ...state(1), branch_on: [0, 1, 1, 1] }
  await settle()
  assert.ok(root.querySelector('.inspector'), 'the inspector stays')
  assert.equal(byText(root, '.inspector h3', /If this branch trips/), null, 'an open branch has no trip list')
}

export async function test_the_contour_legends_carry_their_units() {
  openSmall()
  const root = await app()
  const { contourScale } = await import('../src/map/map')
  const heading = async (kind: string) => {
    contourScale.value = { kind, thresholds: [-10, -5, 0, 5], colors: ['#000', '#111', '#222', '#333'] }
    await settle()
    return text(byText(root, '.legend h3', /contour/))
  }
  assert.equal(await heading('angle'), 'Angle contour °')
  assert.equal(await heading('voltage'), 'Voltage contour pu')
  assert.equal(await heading('lmp'), 'LMP contour $/MWh')
}

// The notice was a pill in the case header cut to 280px (its whole text only a hover away), and gone on every page: it is
// now a bar of its own under the top bar on every view, the whole text, wrapping; the shell's layout makes room for it.
export async function test_the_cases_notice_shows_whole_under_the_top_bar_on_every_view() {
  openSmall()
  const S = await import('../src/store')
  const R = await import('../src/pages/registry')
  const net = S.network.value!
  const words = 'Test notice: a made-up grid, not a real one. Its lines, units and loads are placeholders; do not trade on it.'
  S.cases.value = [{ id: 'unit', title: 'Unit', description: '', available: true } as (typeof S.cases.value)[number]]
  S.caseId.value = 'unit'
  const root = await app()
  const shell = root.querySelector('.app')!
  assert.equal(root.querySelector('.case-notice'), null, 'a case without a notice shows none')
  assert.equal(shell.style.getPropertyValue('--notice-h'), '', 'and takes no room')
  S.network.value = { ...net, case: { ...net.case, notice: words } }
  await settle()
  const bar = root.querySelector('.case-notice')
  assert.ok(bar, 'the open case shows its notice')
  assert.equal(bar!.localName, 'aside', 'in a landmark of its own')
  assert.equal(bar!.getAttribute('aria-label'), 'Case notice')
  assert.equal(text(bar), words, 'the whole text, in words')
  assert.equal(bar!.closest('.topbar'), null, 'under the top bar, not squeezed into it')
  assert.equal(root.querySelector('.topbar [role="note"]'), null, 'the cut-off pill is gone')
  assert.equal(shell.style.getPropertyValue('--notice-h'), '200px', 'the shell knows its height, so what sits under it moves down')
  R.setView('runs')
  await settle()
  assert.equal(text(root.querySelector('.case-notice')), `Unit: ${words}`, 'a page shows it too, naming the case (no picker there)')
  R.setView('network')
  S.network.value = { ...net, case: { ...net.case, notice: null } }
  await settle()
  assert.equal(root.querySelector('.case-notice'), null, 'it goes with the case')
  assert.equal(shell.style.getPropertyValue('--notice-h'), '', 'and gives its room back')
  const rules = [...appCss.matchAll(/\.case-notice\s*{[^}]*}/g)].map((m) => m[0])
  assert.ok(rules.some((r) => /position:\s*absolute/.test(r)), 'a bar of its own')
  for (const r of rules) assert.doesNotMatch(r, /ellipsis|nowrap|max-width/, 'never cut')
}

export async function test_the_open_case_button_lists_every_format() {
  openSmall()
  const S = await import('../src/store')
  S.cases.value = [{ id: 'unit', title: 'Unit', description: '', available: true } as (typeof S.cases.value)[number]]
  const root = await app()
  const btn = root.querySelector('.case-pick-wrap button[aria-label="Open case…"]')
  assert.ok(btn, 'the top bar has the Open-case button')
  assert.match(btn!.getAttribute('title') ?? '', /PSS\/E, CIM, MATPOWER, PowerWorld or PyPSA/)
}

// Overpass's GDEF makes the middot (and five other spacing characters) a mark, so it took no width and overprinted the
// space after it in the Transit theme; the face leaves them to the next font in the stack.
export function test_the_transit_font_leaves_out_its_zero_width_characters() {
  const face = appCss.match(/@font-face\s*{[^}]*font-family:\s*'Overpass'[^}]*}/)?.[0]
  assert.ok(face, "app.css has Overpass's face")
  const range = face!.match(/unicode-range:\s*([^;}]+)/)?.[1]
  assert.ok(range, 'the face has a unicode-range')
  const spans = range!.split(',').map((s) => s.trim().replace(/^U\+/i, '').split('-').map((h) => parseInt(h, 16)))
  const covered = (cp: number) => spans.some(([a, b = a]) => cp >= a && cp <= b)
  for (const cp of [0x60, 0xa8, 0xaf, 0xb4, 0xb7, 0xb8]) assert.ok(!covered(cp), `U+${cp.toString(16)} is left out`)
  for (const cp of [0x20, 0x30, 0x41, 0x61, 0xa0, 0xb0, 0xe9, 0x2013, 0x394]) assert.ok(covered(cp), `U+${cp.toString(16)} stays in Overpass`)
}

export function test_the_shell_names_no_market() {
  assert.doesNotMatch(appSrc, /ERCOT/, 'App.tsx is the public shell')
}

// A map's credit (OpenStreetMap's ODbL) is never hidden: pages other than the network view hide only the network map's
// own controls (a page's own map, such as an extension's, keeps its credit), and a dialog's scrim leaves it showing.
export function test_no_style_hides_a_maps_credit() {
  const rules = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '').split('}').map((r) => r.trim()).filter(Boolean)
  for (const [name, css] of [['app.css', appCss], ['pages.css', pagesCss]] as const) {
    for (const r of rules(css)) {
      const [sel, body = ''] = r.split('{')
      if (!/maplibregl-(ctrl-attrib|control-container)/.test(sel) || !/display:\s*none|visibility:\s*hidden/.test(body)) continue
      for (const s of sel.split(',').map((x) => x.trim()))
        assert.match(s, /#map\s/, `${name}: "${s}" hides a credit outside the network map`)
      assert.doesNotMatch(sel, /\.modal/, `${name}: "${sel}" hides the credit behind a dialog`)
    }
  }
  assert.match(pagesCss, /:root:not\(\[data-view='network'\]\) #map \.maplibregl-control-container/)
}
