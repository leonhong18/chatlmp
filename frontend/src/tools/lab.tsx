import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { Icon } from '../ui/icons'
import { Empty, Section } from '../ui/widgets'
import { registerTool } from './registry'

const SETTING: Record<string, [string, unknown, unknown]> = {
  ac_warm_start: ['ac_warm_start', true, false],
  dc_factor_reuse: ['dc_factor_reuse', true, false],
  fdlf: ['ac_method', 'fdxb', 'nr'],
  ac_controls: ['ac_controls', true, false], // a model: PSS/E tap changers and switched shunts act in AC
  ptdf_threshold: ['ptdf_threshold', 1e-4, 0],
  n1_ac_shortlist: ['n1_ac_top_k', 25, 100000],
  opf_direct_highs: ['opf_backend', 'highs', 'linopy'],
  opf_lp_reuse: ['opf_lp_reuse', true, false],
  pypsa_opf_reuse: ['pypsa_opf_reuse', true, false],
  pypsa_warm_start: ['pypsa_warm_start', true, false],
  // the engine per operation: Chat LMP's kernel (the default) or PyPSA's solver, for comparison
  engine_dc: ['engine_dc', 'kernel', 'pypsa'],
  engine_ac: ['engine_ac', 'kernel', 'pypsa'],
  engine_opf: ['engine_opf', 'kernel', 'pypsa'],
  engine_scopf: ['engine_scopf', 'kernel', 'pypsa'],
}

function Summary() {
  const list = S.approximations.value
  const on = list.filter((a) => a.active).length
  const exact = list.filter((a) => a.active && a.kind === 'exact').length
  return <p class="lab-sum"><b>{on}</b> shortcuts active, {exact} of them exact reformulations · {list.length - on} measured and kept off</p>
}

function fmtErr(e: number | null, metric: string | null) {
  if (e == null) return '—'
  if (metric && metric.includes('pu')) return `${e.toExponential(1)} pu`
  if (metric && (metric.includes('SF error') || metric.includes('LODF error'))) return e.toFixed(4)
  if (metric && metric.includes('missed')) return `${(e * 100).toFixed(0)}% missed`
  if (e === 0) return 'exact'
  if (e < 1e-6) return e.toExponential(1)
  const p = e * 100 // two significant figures, but never exponent notation: 672%, not 6.7e+2%
  return p >= 100 ? F.pct(p, 0) : `${p.toPrecision(2)}%`
}

// The lab measures on whatever cases its machine had, some of which this build may not ship: a case id becomes the
// case's short title when it is here, and an unnamed "case not in this build" when it is not.
const caseName = (id: string) => S.cases.value.find((c) => c.id === id)?.title.split(' · ')[0] ?? null
const NOT_HERE = (n: number) => (n === 1 ? 'one case not in this build' : `${n} cases not in this build`)

const here = (id: string | null | undefined) => !id || !S.cases.value.length || S.cases.value.some((c) => c.id === id)

/** A row's text with its case lists, "(texas2k, ieee118, …)", named by the cases at hand. A parenthesised list is
 * taken for one when it names a case of this build or one the lab measured on. */
function named(s: string | null | undefined, labCases: Set<string>) {
  if (!s || !S.cases.value.length) return s
  return s.replace(/\(([a-z][\w-]*(?:, [a-z][\w-]*)+)\)/g, (m, ids: string) => {
    const all = ids.split(', ')
    if (!all.some((id) => caseName(id) != null || labCases.has(id))) return m
    const titles = all.map(caseName).filter((t): t is string => t != null)
    const gone = all.length - titles.length
    return `(${[...titles, ...(gone ? [NOT_HERE(gone)] : [])].join(', ')})`
  })
}

function LabPanel() {
  const list = S.approximations.value
  const labCases = new Set(list.map((a) => a.case).filter((c): c is string => !!c))
  return (
    <div class="panel-body">
      <Section title="Approximation lab">
        <p class="hint">A shortcut is on by default only when the lab measured it within about 0.1% of the exact
          method on the metric that matters, with at least a 10× speedup. The exact method is one toggle away.
          Full results are in the documentation (Approximations).</p>
      </Section>
      {list.length > 0 && <Summary />}
      {list.length === 0 && <Empty>No lab results yet.</Empty>}
      <ul class="approx-list">
        {list.map((a) => {
          const s = SETTING[a.id]
          return (
            <li class={`approx ${a.active ? 'on' : ''}`}>
              <div class="approx-h">
                <b>{a.title}</b>
                {a.kind && <span class={`badge k-${a.kind}`}>{a.kind === 'exact' ? 'exact' : a.kind === 'model' ? 'model' : 'approx.'}</span>}
                {a.toggle && s ? (
                  <button class={`switch ${a.active ? 'on' : ''}`} role="switch" aria-checked={a.active} aria-label={a.title}
                    onClick={() => A.setApprox({ [s[0]]: a.active ? s[2] : s[1] })}><i /></button>
                ) : <span class="badge">{a.adopted ? 'built in' : 'research'}</span>}
              </div>
              <div class="approx-m">
                <span><small>error</small>{fmtErr(a.error, a.error_metric)}</span>
                <span><small>speedup</small>{a.speedup != null ? `${a.speedup >= 100 ? a.speedup.toFixed(0) : a.speedup.toFixed(1)}×` : '—'}</span>
                <span><small>default</small>{a.adopted == null ? '—' : a.adopted ? 'on' : 'off'}</span>
              </div>
              {a.error_metric && <p class="muted small">{named(a.error_metric, labCases)}</p>}
              {a.summary && <p class="small">{named(a.summary, labCases)}</p>}
              {a.verdict && <p class={`small verdict ${a.adopted ? 'yes' : 'no'}`}>{named(a.verdict, labCases)}</p>}
              <p class="muted small">Exact: {a.exact}</p>
              {!here(a.case) && <p class="muted small">Measured on a case not in this build.</p>}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

registerTool({
  id: 'lab', title: 'Lab', key: 'l', order: 90, icon: Icon.lab, Panel: LabPanel, kinds: ['*'], needs: 'any case',
  status: () => ({ label: `${S.approximations.value.filter((a) => a.active).length} shortcuts on`, tone: 'idle' }),
})
