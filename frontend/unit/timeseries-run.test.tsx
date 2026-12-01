// With no Operating Day picked, the Time series tool's Run the day is disabled, and the button and the panel say
// what is missing.
import assert from 'node:assert/strict'
import { byText, settle, text } from './helpers'
import { setUp } from './timeseries.test'

export async function test_run_the_day_names_the_missing_operating_day() {
  const inputs = { providers: [{ id: 'hourly', title: 'An hourly archive', default: true, owner: 'test' }], sample: null, coupling: 'none' }
  const { root } = await setUp(() => ({ body: {} }), inputs)
  await settle()
  const run = byText(root, 'button', /Run the day/)!
  assert.equal(run.getAttribute('disabled'), 'true', 'no Operating Day: nothing to run')
  assert.match(run.getAttribute('title') ?? '', /Operating Day/, 'the button says why')
  assert.match(text(root.querySelector('.empty-state')), /Pick an Operating Day/, 'and so does the panel')
}
