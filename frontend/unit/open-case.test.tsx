// The Open-case dialog keeps the server's paths and the uploads' ids off screen, and its confidentiality notice names no
// market: the data folder is named in words, an upload without a title is named after its model file.
import assert from 'node:assert/strict'
import type { ImportReport, UploadInfo } from '../src/api'
import { byText, fire, mockFetch, mount, settle, text, until } from './helpers'

const HOME = '/' + 'home/someone'  // a made-up home folder (built in parts: tests/test_no_private_paths.py)
const DIR = `${HOME}/.local/share/chatlmp/uploads`
const report: ImportReport = { format: 'matpower', version: null, files: [`${DIR}/u-3f9a2c/case9.m`], counts: { buses: 9 }, warnings: [], skipped: [], notes: [] }
const uploads: UploadInfo[] = [
  { id: 'u-3f9a2c', case_id: 'upload-u-3f9a2c', title: '', created: 1700000000, files: ['case9.m'], imported: true, format: 'matpower',
    summary: { buses: 9, branches: 9 }, report },
  { id: 'u-77e01b', case_id: 'upload-u-77e01b', title: '', created: 1700000000, files: [], imported: false, report: null },
]

async function dialog() {
  mockFetch((r) => (r.method === 'GET' && r.path === '/api/uploads' ? { body: { uploads, dir: DIR, formats: [] } } : { body: {} }))
  const S = await import('../src/store')
  const { OpenCaseDialog } = await import('../src/ui/open-case')
  S.openCaseDialog.value = {}
  const root = mount(<OpenCaseDialog />)
  await until(() => root.querySelector('.oc-uploads'), 'the uploads to be listed')
  return root
}

export async function test_open_case_notice_names_no_path_and_no_market() {
  const root = await dialog()
  const notice = text(root.querySelector('.oc-notice'))
  assert.match(notice, /a licensed planning case under NDA or CEII rules/)
  assert.match(notice, /in Chat LMP's data folder on this machine/)
  assert.doesNotMatch(notice, /ERCOT|SSWG/)
  assert.ok(!text(root).includes(DIR), 'the uploads folder is not on screen')
  assert.equal(root.querySelectorAll('[title]').filter((el) => (el.getAttribute('title') ?? '').includes(HOME)).length, 0, 'nor in a hover title')
}

export async function test_open_case_untitled_uploads_are_not_named_by_id() {
  const root = await dialog()
  const names = root.querySelectorAll('.oc-u b').map((b) => text(b))
  assert.deepEqual(names, ['case9', 'Untitled upload'])
  assert.ok(!/u-3f9a2c|u-77e01b/.test(text(root)), 'no upload id on screen')
  fire(byText(root, 'button', /^Report$/), 'click')
  await settle()
  assert.equal(text(root.querySelector('#oc-h')), 'case9')
  assert.equal(text(root.querySelector('.imp-files')), 'case9.m')
  assert.ok(!text(root).includes(DIR))
}
