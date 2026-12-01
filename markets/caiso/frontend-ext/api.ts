// The two routes these sections read: POST /api/markets/op/<name> (chatlmp_markets/api.py, the generic ops) and POST
// /api/caiso/op/<name> (chatlmp_caiso/api.py, caiso.*). Both answer with the op's own document, the one the CLI prints;
// a refusal comes back as {error: {code, message, fix}} (an expected one with status 200, so the browser logs nothing),
// shown as the op's reason and fix, never as a broken page.
export class OpError extends Error {
  code: string
  fix: string | null
  constructor(code: string, message: string, fix: string | null) {
    super(message)
    this.name = 'OpError'
    this.code = code
    this.fix = fix
  }
  /** The market lacks this data: an expected state (no files imported for that day yet), not a failure. */
  get missing(): boolean { return this.code === 'unavailable' }
}

export async function call<T>(route: 'markets' | 'caiso', name: string, inputs: Record<string, unknown> = {}): Promise<T> {
  const body = Object.fromEntries(Object.entries(inputs).filter(([, v]) => v !== undefined && v !== null && v !== ''))
  let res: Response
  try {
    res = await fetch(`/api/${route}/op/${encodeURIComponent(name)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    })
  } catch (e: any) {
    throw new OpError('internal', `the API did not answer (${String(e?.message || e)})`, 'start it with scripts/dev')
  }
  let doc: any = null
  try { doc = await res.json() } catch { /* not JSON */ }
  if (!res.ok || doc?.error) {
    const err = doc?.error
    if (err && typeof err.message === 'string') throw new OpError(err.code ?? 'internal', err.message, err.fix ?? null)
    if (res.status === 404) throw new OpError('not_found', `the ${route} route is not mounted`, `load the ${route} plug-in in the API`)
    throw new OpError('internal', `${res.status} ${res.statusText}`, null)
  }
  return doc as T
}

/** The Markets view's day, from its URL (`?mday=`): the core has no module path to another extension's state.ts, so a
 * section reads the URL that view keeps current. Its panels remount per market and day, so this is fresh each render. */
export function currentDay(): string | null {
  return new URLSearchParams(location.search).get('mday')
}
