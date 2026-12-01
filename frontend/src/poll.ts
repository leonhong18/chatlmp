// Following a server-side job (N-1, the security-constrained OPF, transfer capability, hosting, time series): one poll
// loop per run. A poll that fails (a dropped connection, a server hiccup) is retried after a growing pause; only a
// failure that persists through the retries, or one the server means (a 4xx: the job or session is gone), ends the
// loop, and then the caller is told (`lost`), so its panel can say so and offer to resume, never read "running" for ever.
import { ApiError } from './api'

/** The pauses before each retry of a failed poll, ms: about 7 s in all before the loop gives up. */
export const RETRY_MS = [500, 1000, 2000, 4000]

/** The last view of a job that left `running`; the error that ended the loop; or null once `alive()` turned false (a
 * newer run, a case switch, a cancel: whoever ended it shows what follows). */
export type Followed<T> = { view: T } | { lost: Error } | null

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

/** Whether a failed poll is worth repeating: a network failure or a server error, not a refusal. */
export const retryable = (e: unknown) => !(e instanceof ApiError) || e.status >= 500 || e.status === 408 || e.status === 429

export async function followJob<T>(o: {
  first?: T // the view the start request returned; without one (a resume) the first poll goes out at once
  poll: () => Promise<T>
  running: (v: T) => boolean
  every: (v: T) => number // the pause between polls, ms
  alive: () => boolean
  onView?: (v: T) => void // each polled view, while alive
}): Promise<Followed<T>> {
  let v = o.first
  for (;;) {
    if (v !== undefined) {
      if (!o.running(v)) return { view: v }
      await sleep(o.every(v))
      if (!o.alive()) return null
    }
    const got = await pollOnce(o.poll, o.alive)
    if (got === null) return null
    if ('lost' in got) return got
    v = got.view
    o.onView?.(v)
  }
}

// One poll, retried after each failure worth retrying
async function pollOnce<T>(poll: () => Promise<T>, alive: () => boolean): Promise<{ view: T } | { lost: Error } | null> {
  for (let fails = 0; ; fails++) {
    try {
      const view = await poll()
      return alive() ? { view } : null
    } catch (e) {
      if (!alive()) return null
      if (!retryable(e) || fails >= RETRY_MS.length) return { lost: e instanceof Error ? e : new Error(String(e)) }
      await sleep(RETRY_MS[fails])
      if (!alive()) return null
    }
  }
}

/** A lost job as one line for its panel. */
export const lostText = (e: Error) => `Lost contact with the run (${e.message}). It may still be running on the server.`
