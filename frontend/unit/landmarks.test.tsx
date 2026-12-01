// Landmarks: the top bar is the page's one banner. A page's own <header> (the Runs page's, an extension's) is
// not a second one, and its content sits in the main landmark; on the network view the legend sits in a landmark too.
import assert from 'node:assert/strict'
import type { FakeElement } from './dom'
import { openSmall } from './fixtures'
import { mockFetch, mount, settle } from './helpers'

// what a browser maps to the banner landmark: role=banner, or a <header> outside article, aside, main, nav and section
const SCOPES = new Set(['article', 'aside', 'main', 'nav', 'section'])
function banners(root: FakeElement): FakeElement[] {
  return root.querySelectorAll('header, [role=banner]').filter((h) => {
    if (h.getAttribute('role') === 'banner') return true
    if (h.getAttribute('role')) return false
    for (let p = h.parentElement; p; p = p.parentElement) if (SCOPES.has(p.localName) || p.getAttribute('role') === 'main') return false
    return true
  })
}
const inLandmark = (el: FakeElement) => !!el.closest('main, aside, nav, [role=main], [role=complementary], [role=navigation], [role=region]')

async function app(view: string) {
  mockFetch(() => ({ status: 503, body: { detail: 'no server in a unit test' } }))
  await import('../src/tools')
  await import('../src/pages')
  const R = await import('../src/pages/registry')
  R.registerPage({ id: 'unit-page', title: 'Unit page', description: 'A page as an extension writes one', key: '~', order: 99, icon: () => null,
    Page: () => <div class="page unit" aria-label="Unit page"><header class="page-h"><h2>Unit page</h2></header><p class="unit-body">Rows</p></div> })
  R.setView(view)
  ;(await import('../src/store')).welcomeOpen.value = false // a modal dialog is a page of its own (aria-modal)
  const { App } = await import('../src/ui/App')
  const root = mount(<App />)
  await settle()
  return root
}

export async function test_a_page_has_one_banner_and_its_content_in_main() {
  const root = await app('unit-page')
  assert.ok(root.querySelector('.unit-body'), 'the page renders')
  assert.deepEqual(banners(root).map((h) => h.getAttribute('class')), ['topbar'], 'the top bar is the one banner')
  assert.ok(root.querySelector('.unit-body')!.closest('main'), "the page's content is in the main landmark")
}

// A case kind's Legend replaces the grid's (one case kind's once did, as a <div> outside any landmark). The shell now
// puts whatever a kind gives in the one legend frame, so no kind can leave it out.
export async function test_a_case_kinds_legend_is_in_the_legend_landmark() {
  const P = await import('../src/ext/providers')
  P.registerCaseKind({ id: 'unitkind', defaultTool: 'solve', Legend: () => <div class="lg-block unit-kind">Unit kind legend</div> })
  openSmall()
  const S = await import('../src/store')
  S.network.value = { ...S.network.value!, case: { ...S.network.value!.case, kind: 'unitkind' } }
  const root = await app('network')
  const mine = root.querySelector('.unit-kind')
  assert.ok(mine, "the kind's legend renders")
  assert.ok(inLandmark(mine!), "the kind's legend sits in a landmark")
  assert.equal(root.querySelectorAll('.legend').length, 1, 'one legend box')
  assert.equal(mine!.closest('.legend')?.getAttribute('aria-label'), 'Legend')
}

export async function test_the_network_views_legend_is_in_a_landmark() {
  openSmall()
  const root = await app('network')
  const legend = root.querySelector('.legend')
  assert.ok(legend, 'the legend renders')
  assert.ok(inLandmark(legend!), 'the legend sits in a landmark')
  assert.deepEqual(banners(root).map((h) => h.getAttribute('class')), ['topbar'])
}
