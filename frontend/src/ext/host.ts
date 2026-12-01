// The extension host: who registered what. Every registry (views, tools, inspector parts, the providers in
// ext/providers.ts) claims its ids here, so two owners giving one id stop the app at start-up with a message naming
// both, instead of one silently replacing the other. The core registers first (its modules load before
// `virtual:chatlmp-ext`), then each extension in CHATLMP_UI_EXT order (scripts/extensions.mjs writes the marker
// imports that call `enterExtension`), then `sealExtensions` closes loading. A registration after that (a module
// reloaded in development, a test's probe) replaces the earlier one with the same id.

export interface ExtensionInfo { name: string; dir: string; index: number }

export class ExtensionConflict extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'ExtensionConflict'
  }
}

const CORE = 'the core'
let current = CORE
let sealed = false
const loaded: ExtensionInfo[] = []
const owners = new Map<string, string>()

const describe = (e: ExtensionInfo) => `extension "${e.name}" (${e.dir})`

/** The registrations that follow belong to extension `e` (called by the marker modules, in load order). */
export function enterExtension(e: ExtensionInfo) {
  current = describe(e)
  loaded.push(e)
}

/** Loading is over: the extensions, in the order they loaded. */
export function sealExtensions(): ExtensionInfo[] {
  sealed = true
  current = CORE
  return [...loaded]
}

/** Who is registering now: "the core", or an extension's name and directory. */
export function registrant(): string {
  return current
}

/** Claim `id` in `registry` ("tool", "view", "shortcut", "inspector section", …) for the module registering now. Throws
 * ExtensionConflict when it is taken during loading: by another owner, or twice by the same one. */
export function claim(registry: string, id: string) {
  const key = `${registry}\u0000${id}`
  const was = owners.get(key)
  if (was !== undefined && !sealed) {
    throw new ExtensionConflict(was === current
      ? `${registry} "${id}" is registered twice by ${current}`
      : `${registry} "${id}" is registered by both ${was} and ${current}`)
  }
  owners.set(key, current)
}
