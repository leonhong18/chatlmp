import { useState } from 'preact/hooks'
import * as A from '../actions'
import { importedParts, lineColourings, sectionsFor } from '../ext/providers'
import * as F from '../format'
import * as S from '../store'
import { Icon } from '../ui/icons'
import { ConfirmDelete } from '../ui/open-case'
import { Section, Seg, Slider, Stat } from '../ui/widgets'
import { costOptions } from './opf'
import { registerTool } from './registry'

function MismatchChart() {
  const r = S.result.value
  const h = r?.diagnostics.history
  if (!h || h.length < 2) return null
  const vals = h.map((x) => Math.max(x.p, x.q, 1e-9))
  const lo = -8, hi = Math.max(3, Math.ceil(Math.log10(Math.max(...vals))))
  const W = 260, H = 56, n = vals.length, X0 = 44
  const bw = Math.min(20, (W - X0 - 4) / n - 3)
  return (
    <figure class="mm-chart" aria-label="Newton-Raphson mismatch per iteration">
      <svg viewBox={`0 0 ${W} ${H + 14}`} width="100%">
        {[0, -4].map((e) => {
          const y = H - ((e - lo) / (hi - lo)) * H
          return <g><line x1={X0} x2={W} y1={y} y2={y} class="mm-grid" /><text x={X0 - 4} y={y + 3} text-anchor="end" class="mm-tick">1e{e} MW</text></g>
        })}
        {vals.map((v, i) => {
          const y = H - ((Math.log10(v) - lo) / (hi - lo)) * H
          return <rect x={X0 + 2 + i * (bw + 3)} y={Math.max(0, y)} width={bw} height={Math.max(1, H - y)} rx="1.5" class={i === n - 1 ? 'mm-bar last' : 'mm-bar'}>
            <title>{`iteration ${i}: ${v.toExponential(2)} MW`}</title></rect>
        })}
        <text x={X0 + 2} y={H + 12} class="mm-tick">iterations →</text>
      </svg>
    </figure>
  )
}

function Scenario() {
  const net = S.network.value
  const st = S.wstate.value
  const [wind, setWind] = useState<number | null>(null)
  const [areaVal, setAreaVal] = useState<Record<string, number>>({})
  if (!net || !st) return null
  const windNow = S.windShare()
  const areas = Object.entries(net.areas)
  return (
    <Section title="Scenario" aside={<button class="link" onClick={() => A.edit({ op: 'reset' })}>Reset case</button>}>
      {net.case.has_renewables && (
        <Slider label="Wind availability" value={wind ?? windNow} min={0} max={1} step={0.05}
          format={(v) => `${Math.round(v * 100)}% of nameplate`} onInput={setWind}
          onCommit={(v) => { setWind(null); A.edit({ op: 'renewables', fraction: v }) }} />
      )}
      {areas.length > 1 && (
        <details class="areas" open={areas.length <= 8}>
          <summary>Load by area <span class="muted">· units re-dispatch by headroom</span></summary>
          {areas.map(([id, name]) => {
            const f = areaVal[id] ?? st.area_scale[id] ?? 1
            return (
              <Slider label={name} value={f} min={0.5} max={1.5} step={0.05} format={(v) => `× ${v.toFixed(2)}`}
                onInput={(v) => setAreaVal({ ...areaVal, [id]: v })}
                onCommit={(v) => { const n = { ...areaVal }; delete n[id]; setAreaVal(n); A.edit({ op: 'load_scale', area: Number(id), factor: v }) }} />
            )
          })}
        </details>
      )}
      {net.case.cost_models.length > 1 && (
        <div class="row">
          <span class="row-l">Generator costs</span>
          <Seg small value={st.cost_model} onChange={(m) => A.edit({ op: 'cost_model', model: m })}
            options={costOptions(net.case.cost_models)} />
        </div>
      )}
    </Section>
  )
}

function SolvePanel() {
  const r = S.result.value
  const s = r?.summary
  const ac = r?.mode === 'ac'
  return (
    <div class="panel-body">
      <Section title="Power flow">
        <div class="row">
          <Seg label="Solution method" value={S.solveMode.value} onChange={(m) => A.solve(m)}
            options={[{ id: 'dc', label: 'DC', title: 'Linear DC power flow (D)' }, { id: 'ac', label: 'AC Newton', title: 'Full AC Newton-Raphson (A)' }]} />
          <button class="btn primary" onClick={() => A.solve()}><Icon.play size={14} /> Solve <kbd>↵</kbd></button>
        </div>
        {S.acFailure.value && (
          <div class="status bad">
            <b>AC did not converge</b>
            <span>{S.acFailure.value.diagnostics.message} · the map shows the last solution. Lower the stress (wind, load) or solve DC.</span>
            <span class="t">{F.ms(S.acFailure.value.summary.solve_ms)}</span>
          </div>
        )}
        {r && s && (
          <div class={`status ${r.converged ? 'ok' : 'bad'}`}>
            <b>{r.converged ? (ac ? 'Converged' : 'Solved') : 'Did not converge'}</b>
            <span>{ac ? `${s.iterations} iterations · ${s.method}${s.warm_start ? ' · warm start' : ''}` : 'linear · LU reused per topology'}</span>
            <span class="t">{F.ms(s.solve_ms)}</span>
          </div>
        )}
        {ac && <MismatchChart />}
        {r && s && (
          <div class="stats">
            {ac && <Stat label="Losses" value={F.mw1(s.losses_mw)} unit="MW" />}
            {ac && <Stat label="Q-limited units" value={F.count(r.diagnostics.q_limited ?? 0)} />}
            <Stat label="Islands" value={String(s.islands)} tone={s.islands > 1 ? 'warn' : ''} />
            <Stat label="Dead buses" value={String(s.dead_buses)} tone={s.dead_buses > 0 ? 'warn' : ''} />
            {!ac && s.factor_ms !== undefined && <Stat label="Factorization" value={F.ms(s.factor_ms)} />}
            {ac && r.diagnostics.timings && <Stat label="Newton time" value={F.ms(r.diagnostics.timings.solve_ms)} />}
            {ac && r.controls && <Stat label="Tap steps" value={F.count(r.controls.ltc_moves)} />}
            {ac && r.controls && <Stat label="Shunt switchings" value={F.count(r.controls.shunt_moves)} />}
          </div>
        )}
        {ac && r?.controls && (
          <p class="muted small" title="docs/voltage-controls.md">
            Voltage controls: {r.controls.ltc} tap changer{r.controls.ltc === 1 ? '' : 's'} and
            {' '}{r.controls.shunts} switched shunt{r.controls.shunts === 1 ? '' : 's'} · {r.controls.message}
            {r.controls.status.limit + r.controls.status.outside > 0 &&
              ` · ${r.controls.status.limit + r.controls.status.outside} outside their band`}
          </p>
        )}
      </Section>
      <Section title="Display">
        <div class="row">
          <span class="row-l">Lines</span>
          <Seg small value={S.colorMode.value === 'ptdf' || S.colorMode.value === 'price' ? 'loading' : S.colorMode.value} onChange={(m) => (S.colorMode.value = m)}
            options={lineColourings(S.network.value)} />
        </div>
        <div class="row">
          <span class="row-l">Contour</span>
          <Seg small value={S.contour.value} onChange={(m) => (S.contour.value = m)}
            options={[{ id: 'none', label: 'Off' }, { id: 'voltage', label: 'Voltage', disabled: !ac, title: ac ? '' : 'Solve AC for voltages' },
              { id: 'angle', label: 'Angle' }, { id: 'lmp', label: 'LMP', disabled: !S.opf.value, title: S.opf.value ? '' : 'Run the OPF tool first' }]} />
        </div>
        <div class="row">
          <span class="row-l">Flow animation</span>
          <Seg small value={S.animate.value ? 'on' : 'off'} onChange={(m) => (S.animate.value = m === 'on')}
            options={[{ id: 'on', label: 'On' }, { id: 'off', label: 'Paused' }]} />
        </div>
      </Section>
      {sectionsFor('solve').map((x) => <x.Component key={x.id} />)}
      <ImportedModel />
      <Scenario />
    </div>
  )
}

// An uploaded model ("Open case…"): what was read, how it is drawn and what came with it.
const PLACEMENT: Record<string, string> = {
  'aux-substations': 'Substation coordinates from the PowerWorld file',
  'cgmes-gl': 'CIM/CGMES geographical locations (GL profile)',
  file: 'Coordinates from the model file',
  schematic: 'Schematic layout: no coordinates in the model',
}
function ImportedModel() {
  const net = S.network.value
  const im = net?.imported
  if (!net || !im) return null
  const v = im.report?.version
  const mon = im.monitor
  // an importer an extension adds names its own placements (ext/providers.ts registerImportedPart)
  const label = (p: string) => PLACEMENT[p] ?? importedParts.all().find((x) => x.placements?.[p])?.placements?.[p]
  return (
    <Section title="Imported model" aside={`${im.format ?? 'upload'}${v != null && v !== '' ? ` v${v}` : ''}`}>
      <dl class="kv imp-card">
        <dt>Files</dt><dd class="imp-files" title={im.files.join(', ')}>{im.files.join(', ')}</dd>
        <dt>Placement</dt><dd>{label(im.placement ?? '') ?? im.placement ?? '—'}</dd>
        <dt>Contingencies</dt><dd>{im.contingencies ? <>{F.count(im.contingencies)} <small>{im.contingency_source}</small></> : 'none imported'}</dd>
        {mon && <><dt>Monitored set</dt><dd>{F.count(mon.branches)} branches{mon.interfaces.length ? ` · ${mon.interfaces.length} interface${mon.interfaces.length === 1 ? '' : 's'}` : ''} <small>{mon.source}</small></dd></>}
        {importedParts.all().map((x) => x.Rows && <x.Rows key={x.id} />)}
      </dl>
      <div class="insp-actions">
        <button class="btn" onClick={() => (S.openCaseDialog.value = { report: im.upload })}>Report</button>
        <ConfirmDelete label="Delete upload" onYes={() => A.deleteUpload(im.upload)} />
      </div>
    </Section>
  )
}

registerTool({
  id: 'solve', title: 'Solve', key: 's', order: 10, icon: Icon.solve, Panel: SolvePanel, needs: 'physical cases',
  status: () => {
    const r = S.result.value
    if (S.acFailure.value) return { label: 'AC diverged', tone: 'hot' }
    if (!r) return { label: 'not solved', tone: 'idle' }
    return r.mode === 'ac' ? { label: `AC · ${r.summary.iterations ?? 0} it`, tone: 'ok' } : { label: 'DC', tone: 'ok' }
  },
})
