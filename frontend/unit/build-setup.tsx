// One Build-tool change on the small network, with the DC-OPF price on, then the panel's before/after line
// (tools/build-api.ts send, tools/build.tsx OutcomeLine): for unit/build-*.test.tsx.
import assert from 'node:assert/strict'
import { openSmall, result, state } from './fixtures'
import { mockFetch, mount, settle, text, type Reply, type Request } from './helpers'

/** Branch loadings (%) before and after the change, and the DC-OPF's reply after it (before it: $39.49). */
export async function build(opts: { before: (number | null)[]; after: (number | null)[]; opfAfter: Reply }) {
  openSmall(opts.before)
  await import('../src/tools')
  const { getTool } = await import('../src/tools/registry')
  const B = await import('../src/tools/build-api')
  let opfCalls = 0
  mockFetch((r: Request): Reply => {
    if (r.path.endsWith('/opf')) return ++opfCalls === 1 ? { body: { summary: { lmp_load_weighted: 39.49 } } } : opts.opfAfter
    if (r.path.includes('/edit')) {
      return { body: { edit: 'Add load probe at B, 10 MW', state: state(1), history: { undo: [{ label: 'Add load', op: r.body }], redo: [], version: 1 },
        result: result(opts.after, 1), structure: { added: { load: ['probe'] }, removed: {} } } }
    }
    return { body: {} }
  })
  B.priceOn.value = true
  const sent = await B.send({ op: 'add_load', name: 'probe', bus: 2, pd: 10 })
  assert.ok(sent.ok, 'the edit applied')
  const Panel = getTool('build')!.Panel
  const root = mount(<Panel />)
  await settle()
  const line = root.querySelector('.build-out')
  assert.ok(line, 'the before/after line shows')
  return { line: text(line), cls: line!.getAttribute('class') ?? '' }
}
