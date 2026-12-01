// Full-screen pages beside the network view (the Runs page, an extension's pages). Like tools, a page
// registers itself; ui/App.tsx renders the view switch and the active page. The view is in the URL
// (?view=runs) so it survives reloads and the smoke test can open it directly.
import { signal } from '@preact/signals'
import type { ComponentType } from 'preact'
import { claim } from '../ext/host'

export interface PageDef {
  id: string
  title: string // the one name used in the view switch, the page heading, the palette and the keyboard map
  description: string // one line for the welcome view and the palette
  key: string // keyboard shortcut (single character)
  order: number
  icon: (p: any) => any
  Page: ComponentType
  Summary?: ComponentType // readouts for the top bar while the page is open
}

const pages = new Map<string, PageDef>()

export function registerPage(p: PageDef) {
  claim('view', p.id)
  claim('shortcut', p.key)
  pages.set(p.id, p)
}

export function allPages(): PageDef[] {
  return [...pages.values()].sort((a, b) => a.order - b.order)
}

export function getPage(id: string): PageDef | undefined {
  return pages.get(id)
}

export const view = signal<string>(new URLSearchParams(location.search).get('view') || 'network')

export function setView(id: string) {
  view.value = id
  const u = new URL(location.href)
  if (id === 'network') u.searchParams.delete('view')
  else u.searchParams.set('view', id)
  history.replaceState(null, '', u)
  document.documentElement.dataset.view = id
}
document.documentElement.dataset.view = view.value

/** Once every page has registered (main.tsx, after the extensions load): a `?view=` that names no page (a link from a
 * build with another extension, a typo) opens the network view instead of hiding the map behind nothing. */
export function settleView() {
  if (view.value !== 'network' && !pages.has(view.value)) setView('network')
}
