// The Build tool's before/after line says when the DC-OPF has no feasible dispatch after a change (the server's
// 409) or fails, in the warning tone, rather than drop the price from the line and keep it ok.
import assert from 'node:assert/strict'
import { build } from './build-setup'

export async function test_an_infeasible_dispatch_after_a_change_is_said_and_warned() {
  const { line, cls } = await build({ before: [40, 30, 20, 10], after: [41, 31, 21, 11],
    opfAfter: { status: 409, body: { detail: 'OPF Infeasible: no feasible dispatch (load 50,100 MW vs available capacity 400 MW in live islands)' } } })
  assert.match(line, /no feasible dispatch after the change/i)
  assert.match(cls, /build-warn/, 'in the warning tone')
}

export async function test_a_failed_dc_opf_after_a_change_is_said_and_warned() {
  const { line, cls } = await build({ before: [40, 30, 20, 10], after: [41, 31, 21, 11], opfAfter: { status: 500, body: { detail: 'solver crashed' } } })
  assert.match(line, /DC-OPF failed after the change/i)
  assert.match(line, /solver crashed/)
  assert.match(cls, /build-warn/)
}

export async function test_a_feasible_change_keeps_its_price_line() {
  const { line, cls } = await build({ before: [40, 30, 20, 10], after: [41, 31, 21, 11], opfAfter: { body: { summary: { lmp_load_weighted: 41.2 } } } })
  assert.match(line, /load-weighted LMP \$39\.49 → \$41\.20/)
  assert.match(cls, /\bok\b/)
}
