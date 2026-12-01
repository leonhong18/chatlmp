import * as A from '../actions'
import * as F from '../format'
import * as S from '../store'
import { flyToBranches } from '../map/map'
import { Icon } from '../ui/icons'
import { EmptyState, Section, Seg } from '../ui/widgets'
import { registerTool } from './registry'

function OutagePanel() {
  const net = S.network.value
  const st = S.wstate.value
  const r = S.result.value
  const le = S.lastEdit.value
  if (!net || !st) return null
  const open = st.branch_on.map((on, k) => (on ? -1 : k)).filter((k) => k >= 0)
  const worst = r ? r.summary.max_loading_branch : -1
  // the most loaded branch may be a transformer: say "branch", and select it and show it, so the change can be seen
  const openWorst = () => { void A.toggleBranch(worst); S.selection.value = { kind: 'branch', id: worst }; flyToBranches([worst]) }
  return (
    <div class="panel-body">
      <Section title="Switching">
        <p class="hint"><Icon.target size={14} /> Click any line on the map to open or close it. The network re-solves
          ({S.solveMode.value.toUpperCase()}) and the flows animate to the new state.</p>
        {le && (
          <div class="status ok">
            <b>{le.label}</b>
            <span>round trip {F.ms(le.ms)} · solve {F.ms(r?.summary.solve_ms)}</span>
          </div>
        )}
        <div class="row">
          <span class="row-l">Lines show</span>
          <Seg small value={S.colorMode.value === 'delta' ? 'delta' : 'loading'} onChange={(m) => (S.colorMode.value = m)}
            options={[{ id: 'loading', label: 'Loading' }, { id: 'delta', label: 'Δ since last edit' }]} />
        </div>
      </Section>
      <Section title={`Open branches · ${open.length}`} aside={open.length ? <button class="link" onClick={() => A.edit({ op: 'restore_branches' })}>Restore all</button> : null}>
        {open.length === 0 && (
          <EmptyState action={worst >= 0 ? { label: 'Open the most loaded branch', title: S.branchName(worst), onClick: openWorst } : undefined}>All branches in service: click a line on the map to open it.</EmptyState>
        )}
        <ul class="list">
          {open.map((k) => (
            <li class="item">
              <button class="item-main" onClick={() => { S.selection.value = { kind: 'branch', id: k }; flyToBranches([k]) }}>
                <span class="item-t">{S.branchName(k)}</span>
                <span class="item-s">{F.kv(net.branches.kv[k])} · {net.branches.kind[k] === 't' ? 'transformer' : 'line'} · {net.branches.rate[k] > 0
                  ? `${F.mw(net.branches.rate[k])} MVA` : 'unrated'}</span>
              </button>
              <button class="btn sm" onClick={() => A.toggleBranch(k)}>Close</button>
            </li>
          ))}
        </ul>
      </Section>
    </div>
  )
}

registerTool({
  id: 'outage', title: 'Outage', key: 'o', order: 20, icon: Icon.outage, Panel: OutagePanel, needs: 'physical cases',
  status: () => {
    const n = S.wstate.value?.branch_on.filter((on) => !on).length ?? 0
    return n ? { label: `${n} open`, tone: 'warn' } : { label: 'all in service', tone: 'idle' }
  },
  onMapClick: (kind, id) => {
    if (kind !== 'branch') return false
    S.selection.value = { kind: 'branch', id }
    A.toggleBranch(id)
    return true
  },
})
