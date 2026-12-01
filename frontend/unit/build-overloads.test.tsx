// The Build tool's before/after line compares overloads by branch, not by count: two relieved and two new is
// not "as before".
import assert from 'node:assert/strict'
import { build } from './build-setup'

export async function test_overloads_moved_to_other_branches_are_not_as_before() {
  const { line, cls } = await build({ before: [120, 110, 20, 10], after: [20, 10, 120, 110], opfAfter: { body: { summary: { lmp_load_weighted: 40 } } } })
  assert.doesNotMatch(line, /as before/, 'L1 and L2 relieved, L3 and L4 overloaded: not the same overloads')
  assert.match(line, /2 new overloads/)
  assert.match(line, /2 relieved/)
  assert.match(cls, /build-warn/, 'a new overload is a warning')
}

export async function test_the_same_overloads_read_as_before() {
  const { line, cls } = await build({ before: [120, 110, 20, 10], after: [125, 105, 20, 10], opfAfter: { body: { summary: { lmp_load_weighted: 40 } } } })
  assert.match(line, /2 overloads, as before/)
  assert.match(cls, /\bok\b/)
}

export async function test_one_more_overload_reads_as_new() {
  const { line, cls } = await build({ before: [120, 30, 20, 10], after: [120, 30, 101, 10], opfAfter: { body: { summary: { lmp_load_weighted: 40 } } } })
  assert.match(line, /1 new overload\b/)
  assert.doesNotMatch(line, /relieved/)
  assert.match(cls, /build-warn/)
}
