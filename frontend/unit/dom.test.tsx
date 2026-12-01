// The test DOM itself (unit/dom.ts): Preact renders into it, signals re-render it, events reach handlers and bubble to
// the window, and selectors find what they name.
import assert from 'node:assert/strict'
import { signal } from '@preact/signals'
import { fire, mockFetch, mount, settle, text } from './helpers'

export async function test_render_update_and_events() {
  const n = signal(0)
  const seen: string[] = []
  addEventListener('keydown', (e: any) => seen.push(`window:${e.key}`))
  function Counter() {
    return (
      <div class="box" role="group" aria-label="Counter">
        <button class="btn primary" disabled={n.value > 2} onClick={() => n.value++}>Add</button>
        <span data-n={n.value}>{n.value} clicks</span>
        <svg role="img" tabindex={0} onKeyDown={(e) => seen.push(`svg:${e.key}`)}><path d="M0,0" /></svg>
        <input aria-label="Name" tabIndex={-1} />
      </div>
    )
  }
  const root = mount(<Counter />)
  const btn = root.querySelector('.box > button.btn.primary')!
  assert.equal(text(root.querySelector('[data-n]')), '0 clicks')
  fire(btn, 'click')
  fire(btn, 'click')
  await settle()
  assert.equal(root.querySelector('span')!.getAttribute('data-n'), '2')
  assert.equal(btn.getAttribute('disabled'), null)
  fire(btn, 'click')
  await settle()
  assert.equal(btn.getAttribute('disabled'), 'true')
  fire(root.querySelector('svg[role=img]'), 'keydown', { key: 'ArrowLeft' })
  assert.deepEqual(seen, ['svg:ArrowLeft', 'window:ArrowLeft'])
  assert.equal(root.querySelector('svg')!.getAttribute('tabindex'), '0')
  assert.equal(root.querySelector('input[aria-label=Name]')!.getAttribute('tabindex'), '-1')
}

export async function test_the_shell_renders() {
  mockFetch(() => ({ status: 503, body: { detail: 'no server in a unit test' } }))
  await import('../src/tools')
  await import('../src/pages')
  const { App } = await import('../src/ui/App')
  const root = mount(<App />)
  await settle()
  assert.ok(root.querySelector('header.topbar'), 'the top bar renders')
  assert.ok(root.querySelector('nav') || root.querySelector('.view-switch'), 'and its view switch')
}

export async function test_mock_fetch() {
  const seen = mockFetch((r) => (r.path === '/fail' ? { status: 500, body: { detail: 'no' } } : r.path === '/net' ? 'network-error' : { body: { ok: r.body } }))
  assert.deepEqual(await (await fetch('/x', { method: 'POST', body: JSON.stringify(3) })).json(), { ok: 3 })
  assert.equal((await fetch('/fail')).status, 500)
  assert.ok(await fetch('/net').then(() => false, () => true))
  assert.deepEqual(seen.map((r) => `${r.method} ${r.path}`), ['POST /x', 'GET /fail', 'GET /net'])
}
