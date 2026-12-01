// An outage's detail lists the overloads of the result its row reports. AC's when AC solved the outage (none, if
// AC found none, even where the DC screen flagged some), the DC screen's otherwise, and then labelled as the DC screen.
import assert from 'node:assert/strict'
import type { CtgItem } from '../src/api'
import { ctg, ctgItem, openSmall } from './fixtures'
import { mount, settle, text } from './helpers'

const dcOver = { max_loading: 104, worst: 1, worst_label: 'DC-only line', overloads: [{ branch: 1, label: 'DC-only line', loading: 104, base: 60 }] }
const ac = (converged: boolean): CtgItem['ac'] => ({ converged, ms: 3, iterations: converged ? 4 : 30, max_loading: converged ? 88 : null, overloads: [],
  voltage: [], vmin: converged ? 0.98 : null, severity: converged ? 0 : 1e6, new: 0 })

async function detail(item: CtgItem) {
  openSmall()
  const S = await import('../src/store')
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  S.ctg.value = ctg('done', [item], 4)
  S.ctgSelected.value = 0
  const Panel = getTool('contingency')!.Panel
  const root = mount(<Panel />)
  await settle()
  return { row: text(root.querySelector('.ctg .item-s')), detail: text(root.querySelector('.ctg-detail')) }
}

export async function test_an_ac_clean_outage_shows_no_dc_overloads() {
  const { row, detail: d } = await detail(ctgItem({ dc: dcOver, ac: ac(true) }))
  assert.doesNotMatch(row, /overload/, 'the row reports no AC overload')
  assert.doesNotMatch(d, /DC-only line/, 'and the detail lists none (the DC screen flagged one AC does not confirm)')
  assert.match(d, /no branch overloads in AC/i)
}

export async function test_an_ac_unsolvable_outage_labels_its_dc_overloads() {
  const { row, detail: d } = await detail(ctgItem({ dc: dcOver, ac: ac(false) }))
  assert.match(d, /DC-only line/)
  assert.match(d, /DC screen/, "the DC screen's overloads are named as such")
  assert.match(row, /1 DC overload/, 'and so is their count in the row')
}

export async function test_an_outage_not_yet_in_ac_shows_its_dc_screen() {
  const { row, detail: d } = await detail(ctgItem({ dc: dcOver, ac: null }))
  assert.match(row, /· DC · 1 overload/)
  assert.match(d, /DC screen/)
  assert.match(d, /DC-only line/)
}
