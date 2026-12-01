// The Lab writes a relative error of 100% or more as a plain percentage (672%, not 6.7e+2%).
import assert from 'node:assert/strict'
import type { Approx } from '../src/api'
import { mount, settle, text } from './helpers'

const row = (id: string, error: number, metric: string): Approx => ({ id, title: id, exact: 'the exact method', active: false, adopted: false, error,
  error_metric: metric, speedup: 3, summary: null, toggle: false })

export async function test_large_errors_are_plain_percentages() {
  const S = await import('../src/store')
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  S.approximations.value = [row('ptdf_lowrank', 6.724280371765812, 'max |ΔP| / rating at rank 1600'),
    row('dc_vs_ac', 1.1467134586660364, 'max |ΔP| / rating'), row('ptdf_threshold', 0.00796914765196623, 'max of |ΔP|/rating and |ΔLMP|/λ'),
    row('dc_vs_ac_2', 0.3665599273017493, 'max |ΔP| / rating')]
  const Panel = getTool('lab')!.Panel
  const root = mount(<Panel />)
  await settle()
  const errors = root.querySelectorAll('.approx-m > span').filter((s) => /^error/.test(text(s))).map((s) => text(s).replace(/^error/, ''))
  assert.deepEqual(errors, ['672%', '115%', '0.80%', '37%'])
}
