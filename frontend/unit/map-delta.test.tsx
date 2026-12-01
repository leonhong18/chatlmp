// The map: the Δ colouring on a case without ratings, the Δ mode's one name, the station
// labels a selection or a tool's overlay changes, the map's own files beside the page's assets, and a case's data credit.
import assert from 'node:assert/strict'
import mapSrc from '../src/map/map.ts?raw'
import { openSmall } from './fixtures'
import { mockFetch, mount, settle, text } from './helpers'

export async function test_delta_is_a_share_of_the_rating_or_of_the_largest_flow() {
  const { deltaScale } = await import('../src/map/map')
  assert.deepEqual(deltaScale([100, 0, 50], [10, 20, 30]), [100, 0, 50], 'a rated case: each branch its own rating')
  assert.deepEqual(deltaScale([0, 0, 0], [10, -240, null as unknown as number]), [240, 240, 240],
    'no ratings: the largest |flow| before the edit, for every branch')
  assert.deepEqual(deltaScale([0, 0], [0, 0]), [1, 1], 'never a division by zero')
}

async function app(rate: number[], colorMode: string) {
  mockFetch(() => ({ status: 503, body: { detail: 'no server in a unit test' } }))
  await import('../src/tools')
  await import('../src/pages')
  ;(await import('../src/pages/registry')).setView('network')
  openSmall()
  const S = await import('../src/store')
  S.welcomeOpen.value = false
  S.network.value = { ...S.network.value!, branches: { ...S.network.value!.branches, rate } }
  S.colorMode.value = colorMode
  const { App } = await import('../src/ui/App')
  const root = mount(<App />)
  await settle()
  return root
}

export async function test_the_delta_legend_says_what_an_unrated_case_shows() {
  const root = await app([0, 0, 0, 0], 'delta')
  const h = text(root.querySelector('.legend h3'))
  assert.match(h, /^Δ \|flow\| since last edit, % of the largest flow/)
}

export async function test_the_delta_legend_on_a_rated_case() {
  const root = await app([100, 100, 100, 100], 'delta')
  assert.match(text(root.querySelector('.legend h3')), /^Δ loading since last edit/)
}

export async function test_solve_names_the_delta_mode_as_the_other_tools_do() {
  mockFetch(() => ({ status: 503, body: { detail: 'no server in a unit test' } }))
  await import('../src/tools')
  openSmall()
  const { getTool } = await import('../src/tools/registry')
  const Panel = getTool('solve')!.Panel
  const root = mount(<Panel />)
  await settle()
  const labels = root.querySelectorAll('button').map((b) => text(b))
  assert.ok(labels.includes('Δ since last edit'), `the Lines choice reads "Δ since last edit" (${labels.join(' | ')})`)
  assert.ok(!labels.includes('Δ flow'))
}

export async function test_a_station_is_named_once_and_the_selected_one_at_any_zoom() {
  const { stationLabels } = await import('../src/map/map')
  const subs = [0, 1, 2].map((i) => ({ idx: i, lon: -100 + i, lat: 30, name: `S${i}` }))
  const drawn = new Set([0, 1, 2])
  // the selected station: left out of the label layer, named in its own
  let r = stationLabels(subs, [], 1, drawn)
  assert.deepEqual(r.skip, [1])
  assert.equal(r.own?.name, 'S1')
  // a station a tool's overlay names (Build's Connect ends) is named only there, selected or not
  r = stationLabels(subs, [{ lon: -99, lat: 30, n: 'S1' }, { lon: -98, lat: 30, n: 'S2' }], 1, drawn)
  assert.deepEqual(r.skip, [1, 2])
  assert.equal(r.own, null)
  // an overlay point without a name hides nothing; a station without a marker gets no label of its own
  r = stationLabels(subs, [{ lon: -99, lat: 30 }], 0, new Set([1, 2]))
  assert.deepEqual(r.skip, [])
  assert.equal(r.own, null)
  assert.deepEqual(stationLabels(subs, [], null, drawn), { skip: [], own: null })
}

export async function test_the_maps_files_sit_beside_the_pages_assets() {
  const { resourceBase } = await import('../src/map/map')
  assert.equal(resourceBase('/', 'http://127.0.0.1:5180/?case=ieee118'), 'http://127.0.0.1:5180/', 'the default build: the root')
  assert.equal(resourceBase('./', 'http://127.0.0.1:8770/studio/?case=ieee118'), 'http://127.0.0.1:8770/studio/',
    'a relative build under a sub-path: beside the page')
  assert.equal(resourceBase('/studio/', 'http://127.0.0.1:8770/studio/'), 'http://127.0.0.1:8770/studio/')
}

// Every fit leaves room for the case's notice bar under the top bar (the first fit assumed the top bar alone, so a case
// with a notice opened with its northern edge under the bar): the bar's height and the gap above it, measured; none
// without a bar.
export async function test_every_fit_leaves_room_for_the_notice_bar() {
  const root = await app([100, 100, 100, 100], 'loading')
  const { noticeRoom } = await import('../src/map/map')
  const S = await import('../src/store')
  const doc = root as unknown as ParentNode
  assert.equal(noticeRoom(doc), 0, 'no notice: no room')
  S.network.value = { ...S.network.value!, case: { ...S.network.value!.case, notice: 'Test notice: a made-up grid, not a real one.' } }
  await settle()
  const rect = (top: number, bottom: number) => () => ({ left: 0, right: 600, top, bottom, width: 600, height: bottom - top, x: 0, y: 0 })
  root.querySelector('.topbar')!.getBoundingClientRect = rect(10, 66)
  root.querySelector('.case-notice')!.getBoundingClientRect = rect(76, 119.5)
  assert.equal(noticeRoom(doc), 54, 'its height and the gap above it, rounded up')
  const tops = [...mapSrc.matchAll(/padding: \{ top: (\d+)([^,]*),/g)]
  assert.ok(tops.length >= 4, 'the case fit, fit all, fly to branches and fit points')
  for (const t of tops) assert.match(t[2], /\+ (noticeRoom\(\)|room)$/, `top: ${t[1]}${t[2]} leaves the bar's room`)
}

// A case drawn from OpenStreetMap data credits it on the map with or without a basemap (the basemap's credit was the
// only one, so a market case without a basemap showed none): the network payload's `case.attribution` rides on the
// `branches` source, escaped, its web address a link; a case that asks for no credit adds none.
export async function test_the_cases_data_credit_rides_on_the_lines() {
  const { attributionHtml } = await import('../src/map/map')
  const osm = 'Network data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)'
  assert.equal(attributionHtml(osm), 'Network data © OpenStreetMap contributors, ODbL 1.0 '
    + '(<a href="https://www.openstreetmap.org/copyright">https://www.openstreetmap.org/copyright</a>)')
  assert.equal(attributionHtml('Lines <b>& "towers"</b>'), 'Lines &lt;b&gt;&amp; &quot;towers&quot;&lt;/b&gt;', 'text, never markup')
  assert.equal(attributionHtml('see https://example.org/terms.'), 'see <a href="https://example.org/terms">https://example.org/terms</a>.',
    'a full stop after the address stays text')
  for (const none of [null, undefined, '', '  ']) assert.equal(attributionHtml(none), undefined)
  assert.match(mapSrc, /getSource\('branches'\)[\s\S]{0,200}\.attribution = attributionHtml\(net\.case\.attribution\)/,
    'set on the lines each time a network is drawn')
}
