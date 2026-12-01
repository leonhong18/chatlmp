// Package-style sections for the marks check's own test (tests/test_ui_marks.py), loaded after the Markets view as a
// market package's extension is. Each runs an op with its own request, as a package's section must (it cannot import the
// view's `Marks`): one shows the result's `synthetic`, one drops it, one reads nothing, one reads its package's own
// route and drops it, one belongs to another market.
import { useEffect, useState } from 'preact/hooks'
import { registerPanelSection } from '@chatlmp/ext/providers'

function useAnswer(name: string, route = 'markets'): any {
  const [d, setD] = useState<any>(null)
  useEffect(() => {
    fetch(`/api/${route}/op/${name}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then((r) => r.json()).then(setD)
  }, [name])
  return d
}

/** A section reading a package op through the package's own route, as most packages' sections do; it drops the mark. */
function OwnRoute() {
  const d = useAnswer('fxpkg.facts', 'fxpkg')
  if (!d) return <p>loading</p>
  return <p>{d.error ? d.error.message : 'facts read'}</p>
}

function Marked() {
  const d = useAnswer('markets.decompose')
  if (!d) return <p>loading</p>
  return (
    <div>
      {d.synthetic && <div class="mk-synthetic" role="alert"><b>Invented data</b><span>{d.synthetic}</span></div>}
      <p>{d.rows} rows read by the marked section</p>
    </div>
  )
}

function Unmarked() {
  const d = useAnswer('markets.constraints')
  if (!d) return <p>loading</p>
  return <p>{(d.constraints ?? []).length} binding constraints</p>
}

const Static = () => <p>How this market names its loss zones: a static note, no op.</p>

registerPanelSection({ id: '*:prices:marked', tool: 'markets', order: 10, Component: Marked })
registerPanelSection({ id: 'fx_full:constraints:unmarked', tool: 'markets', order: 10, Component: Unmarked })
registerPanelSection({ id: '*:losses:static', tool: 'markets', order: 10, Component: Static })
registerPanelSection({ id: 'fx_full:reserves:own-route', tool: 'markets', order: 10, Component: OwnRoute })
registerPanelSection({ id: 'elsewhere:prices:other', tool: 'markets', order: 10, Component: Unmarked })
