// "Open case…": upload a network model (PSS/E RAW + .con/.mon/.sub, CIM/CGMES, MATPOWER, PowerWorld AUX, a PyPSA
// netCDF or CSV folder, or a zip of them), import it, read the import report, and manage earlier uploads. The files stay on this machine
// (packages/server/src/chatlmp/api/uploads.py); the dialog is opened through S.openCaseDialog.
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks'
import { api, type ImportReport, type UploadInfo } from '../api'
import * as A from '../actions'
import * as F from '../format'
import { setView } from '../pages/registry'
import * as S from '../store'
import { Icon } from './icons'
import { useModal } from './modal'
import { Bar, ErrorState, Loading } from './widgets'

const ACCEPT = '.raw,.con,.mon,.sub,.zip,.xml,.rdf,.m,.aux,.csv,.nc,.gz,.json'
const FORMAT: Record<string, string> = { raw: 'PSS/E RAW', 'psse-raw': 'PSS/E RAW', cgmes: 'CIM/CGMES', matpower: 'MATPOWER', aux: 'PowerWorld AUX', costs: 'Costs', pypsa: 'PyPSA' }
const MODEL_EXT = ['.raw', '.zip', '.xml', '.m', '.aux', '.rdf', '.nc']

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 ** 2) return `${F.num(n / 1024, 1)} KB`
  if (n < 1024 ** 3) return `${F.num(n / 1024 ** 2, 1)} MB`
  return `${F.num(n / 1024 ** 3, 2)} GB`
}
const when = (unix: number) => new Date(unix * 1000).toLocaleString('en-US', { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
const ext = (name: string) => name.slice(name.lastIndexOf('.')).toLowerCase()
const stem = (name: string) => name.slice(0, name.lastIndexOf('.') > 0 ? name.lastIndexOf('.') : undefined)
// a PyPSA CSV folder is many files, none of them the model's name: the import names it after the network
const csvFolder = (fs: File[]) => fs.some((f) => f.name.toLowerCase() === 'buses.csv')
const defaultTitle = (fs: File[]) => csvFolder(fs) ? '' : stem((fs.find((f) => MODEL_EXT.includes(ext(f.name))) ?? fs[0]).name)
const base = (p: string) => p.split(/[\\/]/).pop() ?? p
// an upload without a title is named after its model file, never by its id
const label = (u: UploadInfo) => u.title || stem(base(u.files.find((f) => MODEL_EXT.includes(ext(f))) ?? u.files[0] ?? '')) || 'Untitled upload'

/** The import report: format, record counts, warnings, skipped records, notes and timing. */
export function ImportReportView(props: { report: ImportReport }) {
  const r = props.report
  const counts = Object.entries(r.counts)
  return (
    <div class="imp-report">
      <dl class="kv">
        <dt>Format</dt><dd>{FORMAT[r.format] ?? r.format}{r.version != null && r.version !== '' ? ` · v${r.version}` : ''}</dd>
        <dt>Files</dt><dd class="imp-files">{r.files.map(base).join(', ')}</dd>
        {r.ms != null && <><dt>Read in</dt><dd>{F.ms(r.ms)}</dd></>}
      </dl>
      {counts.length > 0 && (
        <table class="tbl imp-counts">
          <thead><tr><th>Records read</th><th>Count</th></tr></thead>
          <tbody>{counts.map(([k, n]) => <tr><td>{k}</td><td>{F.count(n)}</td></tr>)}</tbody>
        </table>
      )}
      {r.warnings.length > 0 && (
        <section class="imp-sec">
          <h3>Warnings · {F.count(r.warnings.reduce((a, w) => a + w.count, 0))}</h3>
          <ul class="imp-list">
            {r.warnings.map((w) => (
              <li><span class="imp-n warn">{F.count(w.count)}×</span><span>{w.message}{w.examples.length > 0 && <small>e.g. {w.examples.slice(0, 3).join(' · ')}</small>}</span></li>
            ))}
          </ul>
        </section>
      )}
      {r.skipped.length > 0 && (
        <section class="imp-sec">
          <h3>Skipped records · {F.count(r.skipped.reduce((a, w) => a + w.count, 0))}</h3>
          <ul class="imp-list">
            {r.skipped.map((w) => (
              <li><span class="imp-n">{F.count(w.count)}×</span><span><b>{w.record}</b>: {w.reason}{w.examples.length > 0 && <small>e.g. {w.examples.slice(0, 3).join(' · ')}</small>}</span></li>
            ))}
          </ul>
        </section>
      )}
      {r.notes.length > 0 && (
        <section class="imp-sec">
          <h3>Notes</h3>
          <ul class="caveats">{r.notes.map((n) => <li>{n}</li>)}</ul>
        </section>
      )}
      {!r.warnings.length && !r.skipped.length && <p class="muted small">No warnings and nothing skipped.</p>}
    </div>
  )
}

/** "Delete? Yes · No": an inline confirmation in place of the Delete button. */
export function ConfirmDelete(props: { label?: string; onYes: () => Promise<unknown> | void; small?: boolean }) {
  const [ask, setAsk] = useState(false)
  const [busy, setBusy] = useState(false)
  const no = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => { if (ask) no.current?.focus() }, [ask])
  if (!ask) return <button class={`btn danger ${props.small ? 'sm' : ''}`} onClick={() => setAsk(true)}>{props.label ?? 'Delete'}</button>
  return (
    <span class="confirm" role="group" aria-label="Confirm delete">
      <span>Delete?</span>
      <button class={`btn danger ${props.small ? 'sm' : ''}`} disabled={busy}
        onClick={async () => { setBusy(true); await props.onYes(); setBusy(false); setAsk(false) }}>Yes</button>
      <button class={`btn ${props.small ? 'sm' : ''}`} disabled={busy} ref={no} onClick={() => setAsk(false)}>No</button>
    </span>
  )
}

type View =
  | { kind: 'pick' }
  | { kind: 'busy'; stage: 'sending' | 'importing' }
  | { kind: 'report'; id: string; caseId: string; title: string; report: ImportReport | null; buses?: number; branches?: number; fresh: boolean }
  | { kind: 'error'; message: string }

export function OpenCaseDialog() {
  const d = S.openCaseDialog.value
  const ref = useRef<HTMLDivElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<File[]>([])
  const [title, setTitle] = useState('')
  const [drag, setDrag] = useState(false)
  const [prog, setProg] = useState<Record<string, number>>({}) // bytes sent per file
  const [view, setV] = useState<View>({ kind: 'pick' })
  const [list, setList] = useState<{ uploads: UploadInfo[]; dir: string } | null>(null)
  const [listErr, setListErr] = useState<string | null>(null)
  const refresh = () => api.uploads().then((l) => { setList(l); setListErr(null); return l }).catch((e: Error) => { setListErr(e.message); return null })
  const sending = useRef<AbortController | null>(null)
  const busy = view.kind === 'busy'
  // Esc and the close button do nothing while files are being sent or imported: the outcome must be seen here
  useModal(ref, !!d, () => { if (!busy) S.openCaseDialog.value = null })
  useLayoutEffect(() => { if (busy) ref.current?.focus() }, [busy]) // the Import button goes: focus stays in the dialog
  useEffect(() => {
    if (!d) return
    setV({ kind: 'pick' })
    refresh().then((l) => { if (d.report && l) showReport(l.uploads.find((u) => u.id === d.report)) })
  }, [d])
  if (!d) return null
  const close = () => { if (!busy) S.openCaseDialog.value = null }
  const add = (fl: FileList | null) => {
    if (!fl?.length) return
    const byName = new Map(files.map((f) => [f.name, f]))
    for (const f of Array.from(fl)) byName.set(f.name, f) // the same name again replaces the earlier copy
    setFiles([...byName.values()])
    if (view.kind !== 'pick') setV({ kind: 'pick' })
  }
  function showReport(u: UploadInfo | undefined) {
    if (!u) return
    setV({ kind: 'report', id: u.id, caseId: u.case_id, title: label(u), report: u.report, buses: u.summary?.buses, branches: u.summary?.branches, fresh: false })
  }
  const run = async () => {
    let id: string | null = null
    setProg({})
    setV({ kind: 'busy', stage: 'sending' })
    const ctl = (sending.current = new AbortController())
    try {
      const up = await api.newUpload(title.trim() || defaultTitle(files))
      id = up.id
      for (const f of files) await api.putUploadFile(up.id, f, f.name, (sent) => setProg((p) => ({ ...p, [f.name]: sent })), ctl.signal)
      sending.current = null
      setV({ kind: 'busy', stage: 'importing' })
      const r = await api.importUpload(up.id)
      setV({ kind: 'report', id: up.id, caseId: r.case.id, title: r.case.title || 'Imported model', report: r.report, buses: r.case.buses, branches: r.case.branches, fresh: true })
      setFiles([])
      setTitle('')
      await A.refreshCases()
      refresh()
    } catch (e) {
      // the half-made upload is of no use: the files are still listed here, ready to import again
      sending.current = null
      if (id) await api.deleteUpload(id).catch(() => {})
      setV((e as Error).name === 'AbortError' ? { kind: 'pick' } : { kind: 'error', message: (e as Error).message })
    }
  }
  const open = async (caseId: string) => {
    S.openCaseDialog.value = null
    S.closeWelcome()
    await A.refreshCases()
    setView('network')
    if (caseId !== S.caseId.value || !S.network.value) await A.openCase(caseId)
  }
  const del = async (id: string) => {
    if (await A.deleteUpload(id)) {
      if (view.kind === 'report' && view.id === id) setV({ kind: 'pick' })
      refresh()
    }
  }
  const openId = S.network.value?.imported?.upload
  return (
    <div class="modal" role="presentation" onClick={close}>
      <div class="modal-card open-case" role="dialog" aria-modal="true" aria-labelledby="oc-h" tabIndex={-1} ref={ref} onClick={(e) => e.stopPropagation()}>
        <header class="panel-h">
          <h2 id="oc-h">{view.kind === 'report' ? view.title : 'Open case'}</h2>
          <button class="icon-btn sm" aria-label="Close" title="Close (Esc)" disabled={busy} onClick={close}><Icon.close size={16} /></button>
        </header>
        <div class="oc-body">
          {view.kind === 'report' ? (
            <section class="oc-sec">
              {view.fresh && <div class="status ok"><b>Imported</b><span>{F.count(view.buses)} buses · {F.count(view.branches)} branches</span></div>}
              {!view.fresh && view.buses != null && <p class="muted small oc-meta">{F.count(view.buses)} buses · {F.count(view.branches)} branches</p>}
              {view.report ? <ImportReportView report={view.report} /> : <p class="hint">This upload has not been imported.</p>}
              <div class="oc-actions">
                {view.report && <button class="btn primary" onClick={() => open(view.caseId)}>{openId === view.id ? 'Back to the case' : 'Open case'}</button>}
                <ConfirmDelete label="Delete upload" onYes={() => del(view.id)} />
                <span class="oc-spacer" />
                <button class="btn" onClick={() => setV({ kind: 'pick' })}>{view.fresh ? 'Import another' : 'All uploads'}</button>
              </div>
            </section>
          ) : (
            <section class="oc-sec">
              <div class={`drop ${drag ? 'over' : ''}`}
                onDragOver={(e) => { e.preventDefault(); if (!busy) setDrag(true) }} onDragLeave={() => setDrag(false)}
                onDrop={(e) => { e.preventDefault(); setDrag(false); if (!busy) add(e.dataTransfer?.files ?? null) }}>
                <Icon.upload size={22} />
                <p><b>Drop model files here</b> or <button class="link" disabled={busy} onClick={() => input.current?.click()}>choose files…</button></p>
                <p class="muted small">PSS/E RAW with .con, .mon and .sub · CIM/CGMES (.xml, .zip) · MATPOWER .m · PowerWorld .aux · PyPSA .nc or CSV folder · costs .csv</p>
                <input ref={input} class="sr-only" type="file" multiple accept={ACCEPT} aria-label="Model files" tabIndex={-1}
                  onChange={(e) => { const t = e.target as HTMLInputElement; add(t.files); t.value = '' }} />
              </div>
              {files.length > 0 && (
                <ul class="oc-files" aria-label="Chosen files">
                  {files.map((f) => {
                    const sent = prog[f.name]
                    return (
                      <li>
                        <span class="oc-name" title={f.name}>{f.name}</span>
                        <span class="oc-size">{bytes(f.size)}</span>
                        {busy ? (
                          <span class="progress" aria-label={`${f.name} sent`}>
                            <Bar value={sent ?? 0} max={f.size || 1} />{sent != null && sent >= f.size ? 'sent' : `${Math.round(((sent ?? 0) / (f.size || 1)) * 100)}%`}
                          </span>
                        ) : (
                          <button class="icon-btn sm" aria-label={`Remove ${f.name}`} title="Remove" onClick={() => setFiles(files.filter((x) => x !== f))}><Icon.close size={14} /></button>
                        )}
                      </li>
                    )
                  })}
                </ul>
              )}
              <label class="oc-title">
                <span class="row-l">Title <small class="muted">(optional)</small></span>
                <input class="search" value={title} placeholder={files.length ? defaultTitle(files) || 'Named after the network' : 'Named after the model file'}
                  disabled={busy} onInput={(e) => setTitle((e.target as HTMLInputElement).value)} />
              </label>
              <div class="banner oc-notice" role="note">
                <b>Uploaded models may be confidential</b>, for example a licensed planning case under NDA or CEII rules.
                They stay in Chat LMP's data folder on this machine and are never sent anywhere: it only listens on
                127.0.0.1.
              </div>
              {view.kind === 'error' && (
                <ErrorState title="The model could not be imported" message={view.message}
                  hint="Nothing was kept. Check the files (a RAW needs its .con/.mon/.sub alongside; CIM needs every profile), then import again.">
                  <button class="btn" onClick={() => setV({ kind: 'pick' })}>Back to the files</button>
                </ErrorState>
              )}
              <div class="oc-actions">
                {busy
                  ? <>
                      <Loading>{view.stage === 'sending' ? 'Sending the files to the local API…' : 'Importing: reading, placing and checking the model…'}</Loading>
                      {view.stage === 'sending' && <button class="btn" onClick={() => sending.current?.abort()}>Cancel</button>}
                    </>
                  : <button class="btn primary" disabled={!files.length} onClick={run}><Icon.upload size={14} /> Import</button>}
              </div>
            </section>
          )}
          <section class="oc-sec oc-prev">
            <h3>Uploads on this machine{list ? ` · ${list.uploads.length}` : ''}</h3>
            {listErr ? <ErrorState title="The uploads could not be listed" message={listErr} onRetry={refresh} />
              : !list ? <Loading>Listing uploads…</Loading>
              : !list.uploads.length ? <p class="muted small">None yet.</p>
              : (
                <ul class="oc-uploads">
                  {list.uploads.map((u) => (
                    <li class={openId === u.id ? 'on' : ''}>
                      <span class="oc-u">
                        <b>{label(u)}{openId === u.id && <small> · open</small>}</b>
                        <small>{u.imported ? `${u.format_label ?? FORMAT[u.format ?? ''] ?? u.format} · ${F.count(u.summary?.buses)} buses · ${F.count(u.summary?.branches)} branches` : 'not imported'} · {when(u.created)}</small>
                        <small class="oc-ufiles" title={u.files.map(base).join(', ')}>{u.files.map(base).join(', ')}</small>
                      </span>
                      <span class="oc-uact">
                        {u.imported && <button class="btn sm" disabled={busy} onClick={() => open(u.case_id)}>Open</button>}
                        {u.imported && <button class="btn sm" disabled={busy} onClick={() => showReport(u)}>Report</button>}
                        <ConfirmDelete small onYes={() => del(u.id)} />
                      </span>
                    </li>
                  ))}
                </ul>
              )}
          </section>
        </div>
      </div>
    </div>
  )
}
