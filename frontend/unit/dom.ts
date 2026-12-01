// A minimal DOM for the unit tests (scripts/unit.mjs): enough of a browser for Preact to render a component into, for
// tests to read attributes and text and to dispatch events, and for the core's modules to load. Not a browser: no
// layout, no CSS, no default actions. Attributes are plain strings; properties Preact sets (`value`, after a test sets it)
// are plain fields. `install()` puts a fresh document, window and storage on `globalThis` before each test.

type Listener = { fn: (e: any) => unknown; capture: boolean }

export class FakeEvent {
  type: string
  bubbles: boolean
  cancelable: boolean
  defaultPrevented = false
  target: any = null
  currentTarget: any = null
  stopped = false
  stoppedNow = false;
  [k: string]: unknown
  constructor(type: string, init: Record<string, unknown> = {}) {
    this.type = type
    this.bubbles = init.bubbles !== false
    this.cancelable = init.cancelable !== false
    Object.assign(this, init)
  }
  preventDefault() { if (this.cancelable) this.defaultPrevented = true }
  stopPropagation() { this.stopped = true }
  stopImmediatePropagation() { this.stopped = true; this.stoppedNow = true }
}

class Target {
  _on: Record<string, Listener[]> = {}
  addEventListener(type: string, fn: (e: any) => unknown, opt?: boolean | { capture?: boolean }) {
    const capture = typeof opt === 'boolean' ? opt : !!opt?.capture
    const l = (this._on[type] ??= [])
    if (!l.some((x) => x.fn === fn && x.capture === capture)) l.push({ fn, capture })
  }
  removeEventListener(type: string, fn: (e: any) => unknown, opt?: boolean | { capture?: boolean }) {
    const capture = typeof opt === 'boolean' ? opt : !!opt?.capture
    this._on[type] = (this._on[type] ?? []).filter((x) => !(x.fn === fn && x.capture === capture))
  }
  _fire(e: FakeEvent, capture: boolean | null) {
    e.currentTarget = this
    for (const l of [...(this._on[e.type] ?? [])]) {
      if (capture !== null && l.capture !== capture) continue
      l.fn.call(this, e)
      if (e.stoppedNow) break
    }
  }
}

export class FakeNode extends Target {
  nodeType = 1
  parentNode: FakeElement | FakeDocument | null = null
  childNodes: FakeNode[] = []
  ownerDocument: FakeDocument | null = null
  get firstChild() { return this.childNodes[0] ?? null }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] ?? null }
  get nextSibling(): FakeNode | null {
    const p = this.parentNode
    return p ? p.childNodes[p.childNodes.indexOf(this) + 1] ?? null : null
  }
  get previousSibling(): FakeNode | null {
    const p = this.parentNode
    return p ? p.childNodes[p.childNodes.indexOf(this) - 1] ?? null : null
  }
  get parentElement(): FakeElement | null { return this.parentNode instanceof FakeElement ? this.parentNode : null }
  insertBefore(n: FakeNode, ref: FakeNode | null): FakeNode {
    if (n instanceof FakeFragment) {
      for (const c of [...n.childNodes]) this.insertBefore(c, ref)
      return n
    }
    n.parentNode?.removeChild(n)
    const i = ref ? this.childNodes.indexOf(ref) : -1
    if (i < 0) this.childNodes.push(n)
    else this.childNodes.splice(i, 0, n)
    n.parentNode = this as any
    return n
  }
  appendChild(n: FakeNode): FakeNode { return this.insertBefore(n, null) }
  removeChild(n: FakeNode) {
    const i = this.childNodes.indexOf(n)
    if (i >= 0) this.childNodes.splice(i, 1)
    n.parentNode = null
    return n
  }
  remove() { this.parentNode?.removeChild(this) }
  contains(n: FakeNode | null): boolean {
    for (let x: FakeNode | null = n; x; x = x.parentNode) if (x === this) return true
    return false
  }
  get textContent(): string { return this.childNodes.map((c) => c.textContent).join('') }
  set textContent(v: string) {
    for (const c of this.childNodes) c.parentNode = null
    this.childNodes = []
    if (v) this.appendChild(this.ownerDocument!.createTextNode(String(v)))
  }
  dispatchEvent(e: FakeEvent) {
    e.target = this
    const path: Target[] = []
    for (let x: FakeNode | null = this; x; x = x.parentNode) path.push(x)
    path.push(globalThis as unknown as Target)
    for (const t of [...path].reverse().slice(0, -1)) { t._fire(e, true); if (e.stopped) return !e.defaultPrevented }
    this._fire(e, null)
    if (e.bubbles) for (const t of path.slice(1)) { if (e.stopped) break; t._fire(e, false) }
    return !e.defaultPrevented
  }
}

class FakeText extends FakeNode {
  nodeType = 3
  data: string
  constructor(data: string) { super(); this.data = data }
  get textContent() { return this.data }
  set textContent(v: string) { this.data = v }
  get nodeValue() { return this.data }
}

class FakeComment extends FakeText { nodeType = 8 }
class FakeFragment extends FakeNode { nodeType = 11 }

class FakeStyle {
  [k: string]: any
  setProperty(k: string, v: string) { this[k] = v }
  removeProperty(k: string) { delete this[k] }
  getPropertyValue(k: string) { return this[k] ?? '' }
  set cssText(v: string) { for (const k of Object.keys(this)) delete this[k]; if (v) this._css = v }
  get cssText() { return this._css ?? '' }
}

export class FakeElement extends FakeNode {
  localName: string
  namespaceURI: string
  attrs = new Map<string, string>()
  style = new FakeStyle()
  constructor(ns: string, name: string) {
    super()
    this.namespaceURI = ns
    this.localName = name
  }
  get tagName() { return this.namespaceURI.endsWith('/xhtml') ? this.localName.toUpperCase() : this.localName }
  get nodeName() { return this.tagName }
  // as in a browser: an HTML element's attribute names are case-insensitive, an SVG element's are not (an svg given
  // `tabIndex` gets an attribute no browser reads; `tabindex` is the one that makes it focusable)
  private an(n: string) { return this.namespaceURI === HTML ? n.toLowerCase() : n }
  setAttribute(n: string, v: unknown) { this.attrs.set(this.an(n), String(v)) }
  getAttribute(n: string) { return this.attrs.get(this.an(n)) ?? null }
  hasAttribute(n: string) { return this.attrs.has(this.an(n)) }
  removeAttribute(n: string) { this.attrs.delete(this.an(n)) }
  get children() { return this.childNodes.filter((c): c is FakeElement => c instanceof FakeElement) }
  get classList() {
    const get = () => (this.getAttribute('class') ?? '').split(/\s+/).filter(Boolean)
    const put = (xs: string[]) => this.setAttribute('class', xs.join(' '))
    return {
      contains: (c: string) => get().includes(c),
      add: (...cs: string[]) => put([...new Set([...get(), ...cs])]),
      remove: (...cs: string[]) => put(get().filter((x) => !cs.includes(x))),
      toggle: (c: string, on?: boolean) => { const has = get().includes(c); const want = on ?? !has; if (want !== has) put(want ? [...get(), c] : get().filter((x) => x !== c)); return want },
    }
  }
  offsetWidth = 0
  offsetHeight = 0
  clientWidth = 0
  clientHeight = 0
  scrollTop = 0
  get dataset(): Record<string, string> {
    const attr = (k: string) => `data-${k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`
    return new Proxy({} as Record<string, string>, {
      get: (_, k) => (typeof k === 'string' ? this.getAttribute(attr(k)) ?? undefined : undefined),
      set: (_, k, v) => { this.setAttribute(attr(String(k)), v); return true },
      deleteProperty: (_, k) => { this.removeAttribute(attr(String(k))); return true },
      has: (_, k) => this.hasAttribute(attr(String(k))),
      ownKeys: () => [...this.attrs.keys()].filter((k) => k.startsWith('data-')).map((k) => k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())),
      getOwnPropertyDescriptor: (_, k) => (this.hasAttribute(attr(String(k))) ? { enumerable: true, configurable: true, value: this.getAttribute(attr(String(k))) } : undefined),
    })
  }
  focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this }
  blur() { if (this.ownerDocument?.activeElement === this) this.ownerDocument.activeElement = null }
  select() {}
  getBoundingClientRect() { return { left: 0, top: 0, right: 600, bottom: 200, width: 600, height: 200, x: 0, y: 0 } }
  querySelectorAll(sel: string): FakeElement[] { return queryAll(this, sel) }
  querySelector(sel: string): FakeElement | null { return queryAll(this, sel)[0] ?? null }
  matches(sel: string) { return parseSelector(sel).some((s) => matchChain(this, s)) }
  closest(sel: string): FakeElement | null {
    for (let x: FakeNode | null = this; x instanceof FakeElement; x = x.parentNode) if (x.matches(sel)) return x
    return null
  }
}

export class FakeDocument extends FakeNode {
  nodeType = 9
  documentElement: FakeElement
  head: FakeElement
  body: FakeElement
  activeElement: FakeElement | null = null
  hidden = false
  visibilityState = 'visible'
  constructor() {
    super()
    this.ownerDocument = this
    this.documentElement = this.createElement('html')
    this.head = this.createElement('head')
    this.body = this.createElement('body')
    this.appendChild(this.documentElement)
    this.documentElement.appendChild(this.head)
    this.documentElement.appendChild(this.body)
  }
  get namespaceURI() { return HTML }
  createElementNS(ns: string | null, name: string) {
    const el = new FakeElement(ns ?? HTML, name)
    el.ownerDocument = this
    return el
  }
  createElement(name: string) { return this.createElementNS(HTML, name) }
  createTextNode(data: string) { const t = new FakeText(String(data)); t.ownerDocument = this; return t }
  createComment(data: string) { const t = new FakeComment(String(data)); t.ownerDocument = this; return t }
  createDocumentFragment() { const f = new FakeFragment(); f.ownerDocument = this; return f }
  getElementById(id: string) { return this.documentElement.querySelector(`#${id}`) }
  querySelectorAll(sel: string) { return this.documentElement.querySelectorAll(sel) }
  querySelector(sel: string) { return this.documentElement.querySelector(sel) }
}

const HTML = 'http://www.w3.org/1999/xhtml'

// ---- selectors: compound (tag, #id, .class, [attr], [attr=v], [attr^=v], [attr*=v]) joined by ' ' or '>', and ',' --
type Simple = { tag?: string; id?: string; classes: string[]; attrs: { name: string; op?: string; value?: string }[] }
type Chain = { parts: Simple[]; joins: string[] } // joins[i] links parts[i] to parts[i + 1]

function parseSimple(s: string): Simple {
  const out: Simple = { classes: [], attrs: [] }
  const re = /([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:([\^*$]?=)(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g
  let m: RegExpExecArray | null
  let at = 0
  while ((m = re.exec(s))) {
    if (m.index !== at) throw new Error(`unsupported selector: ${s}`)
    at = re.lastIndex
    if (m[1]) out.tag = m[1].toLowerCase()
    else if (m[2]) out.id = m[2]
    else if (m[3]) out.classes.push(m[3])
    else out.attrs.push({ name: m[4], op: m[5], value: m[6] ?? m[7] ?? m[8] })
  }
  if (at !== s.length) throw new Error(`unsupported selector: ${s}`)
  return out
}

// Split `s` at `sep` (a character test) outside [...] and quotes.
function splitOutside(s: string, sep: (c: string) => boolean): string[] {
  const out: string[] = []
  let cur = '', depth = 0, quote = ''
  for (const c of s) {
    if (quote) { if (c === quote) quote = ''; cur += c; continue }
    if (c === '"' || c === "'") { quote = c; cur += c; continue }
    if (c === '[') depth++
    if (c === ']') depth--
    if (!depth && sep(c)) { out.push(cur); cur = ''; continue }
    cur += c
  }
  out.push(cur)
  return out
}

function parseSelector(sel: string): Chain[] {
  return splitOutside(sel, (c) => c === ',').map((one) => {
    const spaced = splitOutside(one, (c) => c === '>').map((x) => x.trim()).join(' > ')
    const tokens = splitOutside(spaced.trim(), (c) => /\s/.test(c)).filter(Boolean)
    const parts: Simple[] = []
    const joins: string[] = []
    for (const t of tokens) {
      if (t === '>') { joins[parts.length - 1] = '>'; continue }
      if (parts.length && joins[parts.length - 1] === undefined) joins[parts.length - 1] = ' '
      parts.push(parseSimple(t))
    }
    return { parts, joins }
  })
}

function matchSimple(el: FakeElement, s: Simple) {
  if (s.tag && el.localName.toLowerCase() !== s.tag) return false
  if (s.id && el.getAttribute('id') !== s.id) return false
  const cls = (el.getAttribute('class') ?? '').split(/\s+/)
  if (s.classes.some((c) => !cls.includes(c))) return false
  for (const a of s.attrs) {
    const v = el.getAttribute(a.name)
    if (v === null) return false
    if (a.op === '=' && v !== a.value) return false
    if (a.op === '^=' && !v.startsWith(a.value!)) return false
    if (a.op === '*=' && !v.includes(a.value!)) return false
    if (a.op === '$=' && !v.endsWith(a.value!)) return false
  }
  return true
}

function matchChain(el: FakeElement, c: Chain, i = c.parts.length - 1): boolean {
  if (!matchSimple(el, c.parts[i])) return false
  if (i === 0) return true
  const up = (x: FakeNode | null) => (x instanceof FakeElement ? x : null)
  if (c.joins[i - 1] === '>') { const p = up(el.parentNode); return !!p && matchChain(p, c, i - 1) }
  for (let p = up(el.parentNode); p; p = up(p.parentNode)) if (matchChain(p, c, i - 1)) return true
  return false
}

function queryAll(root: FakeElement, sel: string): FakeElement[] {
  const chains = parseSelector(sel)
  const out: FakeElement[] = []
  const walk = (n: FakeNode) => {
    for (const c of n.childNodes) {
      if (!(c instanceof FakeElement)) continue
      if (chains.some((ch) => matchChain(c, ch))) out.push(c)
      walk(c)
    }
  }
  walk(root)
  return out
}

// ---- the globals --------------------------------------------------------------------------------------------------
// Node's own timers, kept on the first load: every test loads this module afresh after an earlier install() replaced
// the globals, and wrapping that wrapper would carry an earlier test's scaleTimers(0) into this one.
const realTimers = ((globalThis as any).__unitRealTimers ??= { setTimeout: globalThis.setTimeout, setInterval: globalThis.setInterval })
const realSetTimeout: typeof setTimeout = realTimers.setTimeout
const realSetInterval: typeof setInterval = realTimers.setInterval
let timeScale = 1

/** Scale the timers' delays (0: as soon as the event loop turns), for poll loops that wait between requests. Only
 * delays under 30 s: the module runner's own minute-long timeouts keep theirs. */
export function scaleTimers(k: number) { timeScale = k }
const scaled = (ms: number) => (ms < 30000 ? ms * timeScale : ms)

/** A fresh document, window and storage, with `url` as the location. */
export function install(url = 'http://127.0.0.1/') {
  const g = globalThis as any
  const doc = new FakeDocument()
  const store = new Map<string, string>()
  timeScale = 1
  g._on = {} // the window's listeners
  Object.assign(g, {
    window: g,
    self: g,
    document: doc,
    location: new URL(url),
    history: { replaceState() {}, pushState() {} },
    localStorage: { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, String(v)), removeItem: (k: string) => store.delete(k) },
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    requestAnimationFrame: (cb: (t: number) => void) => realSetTimeout(() => cb(performance.now()), 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} takeRecords() { return [] } },
    getComputedStyle: () => new Proxy({}, { get: (_, k) => (k === 'getPropertyValue' ? () => '' : '') }),
    Event: FakeEvent,
    KeyboardEvent: FakeEvent,
    MouseEvent: FakeEvent,
    Node: FakeNode,
    Element: FakeElement,
    HTMLElement: FakeElement,
    SVGElement: FakeElement,
    setTimeout: (fn: (...a: unknown[]) => void, ms = 0, ...a: unknown[]) => realSetTimeout(fn, scaled(ms), ...a),
    setInterval: (fn: (...a: unknown[]) => void, ms = 0, ...a: unknown[]) => realSetInterval(fn, Math.max(1, scaled(ms)), ...a),
  })
  // bound: a module calls them bare (`addEventListener('keydown', …)`)
  g.addEventListener = (...a: Parameters<Target['addEventListener']>) => Target.prototype.addEventListener.apply(g, a)
  g.removeEventListener = (...a: Parameters<Target['removeEventListener']>) => Target.prototype.removeEventListener.apply(g, a)
  g._fire = Target.prototype._fire
  g.dispatchEvent = (e: FakeEvent) => { e.target = g; g._fire(e, null); return !e.defaultPrevented }
  if (!('navigator' in g)) g.navigator = { clipboard: { writeText: async () => {} }, userAgent: 'unit' }
  return doc
}
