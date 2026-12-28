// A page small enough for unit tests, that React can draw in: elements, text, events, and a list that scrolls with
// rows of a given height. It counts the elements made, so a test can say how much work an update was, without a clock.
type Listener = (e: Record<string, unknown>) => void

/** The list that scrolls: how tall it is, and its rows (data-row). The empty space between them has its own height. */
export type Sizes = { isList: (e: PageElement) => boolean; height: number; row: (id: string) => number }
let sizes: Sizes | null = null

class PageNode {
  parentNode: PageElement | null = null
  childNodes: PageNode[] = []
  ownerDocument: unknown = null
  nodeType: number
  nodeName: string
  constructor(type: number, name: string) { this.nodeType = type; this.nodeName = name }
  get nextSibling(): PageNode | null {
    const all = this.parentNode?.childNodes ?? []
    return all[all.indexOf(this) + 1] ?? null
  }
  get firstChild(): PageNode | null { return this.childNodes[0] ?? null }
  get lastChild(): PageNode | null { return this.childNodes.at(-1) ?? null }
  get parentElement() { return this.parentNode }
  get isConnected(): boolean { return this.nodeType === 9 || !!this.parentNode?.isConnected }
  contains(n: PageNode | null): boolean { return !!n && (n === this || this.contains(n.parentNode)) }
  get textContent(): string { return this.childNodes.map((c) => c.textContent).join('') }
  set textContent(text: string) {
    this.childNodes = []
    if (text) this.appendChild(new PageText(text))
  }
  appendChild<T extends PageNode>(n: T): T { return this.insertBefore(n, null) }
  insertBefore<T extends PageNode>(n: T, at: PageNode | null): T {
    n.parentNode?.removeChild(n)
    this.childNodes.splice(at ? this.childNodes.indexOf(at) : this.childNodes.length, 0, n)
    n.parentNode = this as unknown as PageElement
    return n
  }
  removeChild<T extends PageNode>(n: T): T {
    this.childNodes = this.childNodes.filter((c) => c !== n)
    n.parentNode = null
    return n
  }
}

class PageText extends PageNode {
  nodeValue: string
  constructor(text: string) { super(3, '#text'); this.nodeValue = text }
  get data() { return this.nodeValue }
  set data(v: string) { this.nodeValue = v }
  get textContent() { return this.nodeValue }
  set textContent(v: string) { this.nodeValue = v }
}

export class PageElement extends PageNode {
  attributes = new Map<string, string>()
  style: Record<string, unknown> = { setProperty: () => {} }
  listeners = new Map<string, Set<Listener>>()
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  value = ''
  at = 0  // scrolled this far
  constructor(name: string, doc: unknown) { super(1, name.toUpperCase()); this.ownerDocument = doc }
  get tagName() { return this.nodeName }
  get children() { return this.childNodes.filter((c): c is PageElement => c.nodeType === 1) }
  get dataset() {
    return new Proxy({}, {
      get: (_, k) => this.attributes.get(`data-${String(k)}`),
      has: (_, k) => this.attributes.has(`data-${String(k)}`),
      set: (_, k, v) => { this.attributes.set(`data-${String(k)}`, String(v)); return true },
      deleteProperty: (_, k) => { this.attributes.delete(`data-${String(k)}`); return true },
    }) as Record<string, string | undefined>
  }
  setAttribute(k: string, v: unknown) { this.attributes.set(k, String(v)) }
  getAttribute(k: string) { return this.attributes.get(k) ?? null }
  hasAttribute(k: string) { return this.attributes.has(k) }
  removeAttribute(k: string) { this.attributes.delete(k) }
  addEventListener(k: string, fn: Listener) { this.listeners.set(k, (this.listeners.get(k) ?? new Set()).add(fn)) }
  removeEventListener(k: string, fn: Listener) { this.listeners.get(k)?.delete(fn) }
  fire(k: string) { for (const fn of this.listeners.get(k) ?? []) fn({ type: k, target: this, currentTarget: this }) }
  /** Every element under this one, in order. */
  all(): PageElement[] { return this.children.flatMap((c) => [c, ...c.all()]) }
  matches(one: string): boolean {  // tag, .class, [attribute] and [attribute="value"], as the chat asks for them
    const m = /^([a-z]*)((?:\.[\w-]+)*)((?:\[[\w-]+(?:="[^"]*")?\])*)$/.exec(one.trim())
    if (!m) throw new Error(`not a selector this page knows: ${one}`)
    const names = (this.attributes.get('class') ?? '').split(' ')
    return (!m[1] || m[1].toUpperCase() === this.nodeName) && m[2].split('.').filter(Boolean).every((c) => names.includes(c))
      && [...m[3].matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, k, v]) => this.attributes.has(k) && (v === undefined || this.attributes.get(k) === v))
  }
  querySelectorAll(selector: string) { return this.all().filter((e) => selector.split(',').some((s) => e.matches(s))) }
  querySelector(selector: string) { return this.querySelectorAll(selector)[0] ?? null }
  closest(selector: string): PageElement | null {
    return selector.split(',').some((s) => this.matches(s)) ? this : this.parentNode?.nodeType === 1 ? this.parentNode.closest(selector) : null
  }
  /** The box the rows are in, for the list; the list, for that box. */
  get rows() { return this.all().find((e) => e.getAttribute('role') === 'list') }
  get list(): PageElement | null { return sizes?.isList(this) ? this : this.parentElement?.nodeType === 1 ? this.parentElement.list : null }
  get size(): number {
    if (this.dataset.row !== undefined) return sizes?.row(this.dataset.row) ?? 0
    return this.children.length && this.getAttribute('role') === 'list' ? this.children.reduce((n, e) => n + e.size, 0)
      : parseFloat(String(this.style.height ?? 0)) || 0
  }
  get hidden(): boolean { return (this.attributes.get('class') ?? '').split(' ').includes('hidden') || !!(this.parentElement instanceof PageElement && this.parentElement.hidden) }
  get clientHeight() { return sizes?.isList(this) && !this.hidden ? sizes.height : 0 }
  get scrollHeight() { return this.rows?.size ?? 0 }
  get scrollTop() {  // what scrolls got shorter: a browser cuts it to the new end, before anyone can ask
    if (this.clientHeight) this.at = Math.max(0, Math.min(this.at, this.scrollHeight - this.clientHeight))
    return this.at
  }
  set scrollTop(v: number) { this.at = Math.max(0, Math.min(v, this.scrollHeight - this.clientHeight)) }
  getBoundingClientRect() {
    const list = this.list, box = list?.rows
    let top = 0, height = this === list ? this.clientHeight : 0
    if (list && box && box.contains(this)) {
      top = -list.scrollTop
      height = this.size
      for (const e of this === box ? [] : box.children) { if (e.contains(this)) break; top += e.size }
    }
    return { top, height, bottom: top + height, left: 0, right: 0, width: 0 }
  }
  scrollTo(to: { top: number }) { this.scrollTop = to.top; this.fire('scroll') }
  scrollIntoView() {}
  focus() {}
  select() {}
}

/** Puts the page in place of the browser's; made: elements made so far. */
export function testPage(as: Sizes) {
  sizes = as
  const page = { made: 0, selection: null as null | { anchorNode: PageNode; focusNode: PageNode }, document: null as unknown as PageNode }
  const watching: { el: PageElement; was: string; fn: () => void }[] = []
  const now = (e: PageElement) => `${e.clientHeight} ${e.scrollHeight} ${e.size}`
  class ResizeObserver {
    fn: () => void
    constructor(fn: () => void) { this.fn = fn }
    observe(el: PageElement) { watching.push({ el, was: '', fn: this.fn }) }
    unobserve() {}
    disconnect() { for (let i = watching.length - 1; i >= 0; i--) if (watching[i].fn === this.fn) watching.splice(i, 1) }
  }
  /** Tells the ResizeObservers what changed size, as a browser does before it shows the page. */
  const resized = () => {
    for (let k = 0; k < 20; k++) {
      const changed = watching.filter((w) => w.was !== now(w.el))
      for (const w of changed) w.was = now(w.el)
      if (!changed.length) return
      for (const fn of new Set(changed.map((w) => w.fn))) fn()
    }
    throw new Error('the page never comes to rest')
  }
  const doc = Object.assign(new PageNode(9, '#document'), {
    createElement: (n: string) => { page.made++; return new PageElement(n, doc) },
    createElementNS: (ns: string, n: string) => { page.made++; return Object.assign(new PageElement(n, doc), { namespaceURI: ns }) },
    createTextNode: (v: string) => new PageText(v),
    addEventListener: () => {}, removeEventListener: () => {}, activeElement: null, hidden: false,
  })
  const body = new PageElement('body', doc)
  doc.appendChild(body)
  Object.assign(doc, { body, documentElement: body, querySelector: (s: string) => body.querySelector(s) })
  const win = Object.assign(new PageElement('window', doc), {
    document: doc, getSelection: () => page.selection, HTMLIFrameElement: class {}, event: undefined,
    requestAnimationFrame: (fn: () => void) => setTimeout(fn), cancelAnimationFrame: clearTimeout,
    matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }), location: { protocol: 'http:', search: '' },
  })
  Object.assign(doc, { defaultView: win })
  page.document = doc
  return { page, body, win, resized, globals: { ResizeObserver, window: win, document: doc, Element: PageElement, Node: Object.assign(PageNode, { DOCUMENT_POSITION_FOLLOWING: 4 }),
    HTMLElement: PageElement, matchMedia: win.matchMedia, requestAnimationFrame: win.requestAnimationFrame,
    cancelAnimationFrame: win.cancelAnimationFrame, IS_REACT_ACT_ENVIRONMENT: true } }
}

/** The rows seen in the list now, each with where its top is in the view; empty: space where rows should be shows. */
export function inView(list: PageElement) {
  let y = -list.scrollTop, empty = 0
  const seen: { id: string; top: number }[] = []
  for (const e of list.rows?.children ?? []) {
    const top = y
    y += e.size
    if (y < 0.5 || top > list.clientHeight - 0.5) continue
    if (e.dataset.row === undefined) empty++
    else seen.push({ id: e.dataset.row, top })
  }
  return { seen, empty }
}
