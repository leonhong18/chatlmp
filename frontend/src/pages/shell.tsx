// The pieces ui/App.tsx mounts for pages: the view switch in the top bar, the page host, the page's own
// top-bar readouts, and the page keyboard shortcuts.
import { claim } from '../ext/host'
import { allPages, getPage, setView, view } from './registry'

// The keys the shell handles itself (ui/App.tsx useKeys) and the network view's: a page or tool claiming one is refused
// at start-up, as two claiming one key are (ext/host.ts).
for (const k of ['n', 'a', 'd', 'f', 'k', 'v', 'y', 'm', '0', '[', ']', '/', '?']) claim('shortcut', k)

// The network view and every page, in switch order: one name and one key per view, used everywhere.
export const views = () => [{ id: 'network', title: 'Network', key: 'n', description: 'The map and the analysis tools for the open case' },
  ...allPages().map((p) => ({ id: p.id, title: p.title, key: p.key, description: p.description }))]

export function ViewSwitch() {
  return (
    <nav class="view-switch seg seg-sm" aria-label="View">
      {views().map((o) => (
        <button aria-pressed={view.value === o.id} aria-keyshortcuts={o.key.toUpperCase()} title={`${o.title} (${o.key.toUpperCase()})`}
          onClick={() => setView(o.id)}>{o.title}</button>
      ))}
    </nav>
  )
}

// The page is the document's main landmark: its own <header> is then the page's heading row, not a second banner
// beside the top bar's. The wrapper has no box of its own to speak of (a page positions itself, pages.css `.page`).
export function PageHost() {
  const p = getPage(view.value)
  return p ? <main class="page-host" aria-label={p.title}><p.Page /></main> : null
}

export function PageSummary() {
  const p = getPage(view.value)
  return p?.Summary ? <p.Summary /> : <div class="summary" />
}

export const onPage = () => view.value !== 'network' && !!getPage(view.value)

// Returns true when the key was a view switch, or when a page is open and the key belongs to the map tools.
export function pageKey(k: string): boolean {
  const lk = k.toLowerCase()
  if (lk === 'n' && view.value !== 'network') { setView('network'); return true }
  const p = allPages().find((x) => x.key === lk)
  if (p && k.length === 1) { setView(view.value === p.id ? 'network' : p.id); return true }
  return onPage() && !['y', 'm', '?', '/', 'escape'].includes(lk)
}
