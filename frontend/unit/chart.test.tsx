// A chart that picks an interval (HourChart with onSelect) works from the keyboard: it takes focus, arrows move
// the pick (Home and End jump to the ends), its value is announced, and the keys stop at the chart (the time-series
// tool's own arrow keys would step the hour a second time). A chart that picks nothing stays an image.
import assert from 'node:assert/strict'
import { fire, mount, settle, text } from './helpers'

const lines = [{ id: 'a', label: 'Price', color: '#000000', values: [10, 20, 30, 40] }]
const labels = ['HE 1', 'HE 2', 'HE 3', 'HE 4']

export async function test_the_interval_can_be_picked_from_the_keyboard() {
  const { HourChart } = await import('../src/pages/chart')
  const { signal } = await import('@preact/signals')
  const sel = signal(1)
  const picked: number[] = []
  const atWindow: string[] = []
  addEventListener('keydown', (e: any) => atWindow.push(e.key))
  function Chart() {
    return <HourChart lines={lines} fmt={(v) => `$${v}`} xLabels={labels} selected={sel.value} ariaLabel="Price by hour"
      onSelect={(i) => { picked.push(i); sel.value = i }} />
  }
  const root = mount(<Chart />)
  await settle()
  const svg = root.querySelector('svg')!
  assert.equal(svg.getAttribute('tabindex'), '0', 'the chart takes focus')
  assert.equal(svg.getAttribute('role'), 'slider')
  assert.equal(svg.getAttribute('aria-valuetext'), 'HE 2')
  fire(svg, 'keydown', { key: 'ArrowRight' })
  await settle()
  fire(svg, 'keydown', { key: 'ArrowRight' })
  await settle()
  fire(svg, 'keydown', { key: 'ArrowRight' }) // already at the last hour
  await settle()
  fire(svg, 'keydown', { key: 'Home' })
  await settle()
  fire(svg, 'keydown', { key: 'End' })
  await settle()
  fire(svg, 'keydown', { key: 'ArrowLeft' })
  await settle()
  assert.deepEqual(picked, [2, 3, 3, 0, 3, 2])
  assert.equal(svg.getAttribute('aria-valuetext'), 'HE 3')
  assert.deepEqual(atWindow, [], 'the chart keeps the keys it handles')
  fire(svg, 'keydown', { key: 'x' })
  assert.deepEqual(atWindow, ['x'], 'and lets the others through')
  fire(svg, 'focus', { bubbles: false })
  await settle()
  assert.match(text(root.querySelector('.hc-tip')), /HE 3.*\$30/, 'focused, it shows the picked hour as hover does')
}

export async function test_a_chart_that_picks_nothing_stays_an_image() {
  const { HourChart } = await import('../src/pages/chart')
  const root = mount(<HourChart lines={lines} fmt={(v) => `$${v}`} xLabels={labels} ariaLabel="Price by hour" />)
  await settle()
  const svg = root.querySelector('svg')!
  assert.equal(svg.getAttribute('role'), 'img')
  assert.equal(svg.getAttribute('tabindex'), null)
}
