// The small steps between reading Markdown and drawing it (unified plugins): HTML typed in the text shown as text,
// $$…$$ alone on a line drawn as display math, paths in an agent's reply made links, what you look for marked,
// and each block's source lines kept for Split's scroll in step.

import type { Element, ElementContent, Root as HastRoot, Text as HastText } from 'hast'
import type { Link, Nodes, PhrasingContent, Root, RootContent, Text } from 'mdast'
import type { Options } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'

import { findPaths, spot, type Spot } from '../chat/paths'
import { splitHits } from '../reader/hits'
import { ltrRuns, RIGHT, turns } from './ltr'

type MdParent = { type: string; children: RootContent[]; url?: string; data?: Link['data'] }

const BLOCK = new Set(['root', 'blockquote', 'listItem', 'footnoteDefinition'])

function eachParent(node: Nodes, fn: (p: MdParent) => void) {
  if (!('children' in node)) return
  fn(node as MdParent)
  for (const c of (node as MdParent).children) eachParent(c, fn)
}

/** Display math in a box of its own (a wide formula scrolls in it, and the box keeps its source lines when KaTeX
 *  draws the formula in the place of its <pre>). */
const displayMath = (value: string, position: Nodes['position']): RootContent => ({ type: 'math', value, position,
  data: { hName: 'div', hProperties: { className: ['md-math'] }, hChildren: [{ type: 'element', tagName: 'pre',
    properties: {}, children: [{ type: 'element', tagName: 'code', properties: { className: ['language-math', 'math-display'] },
      children: [{ type: 'text', value }] }] }] } })

/** Raw HTML shows as the text it is (it never runs or restyles the page); an <!-- comment --> shows nothing.
 *  A paragraph of nothing but $$…$$ is display math, as it is on its own lines. */
export function remarkTidy() {
  return (tree: Root, file: { value: unknown }) => {
    const src = String(file.value)
    eachParent(tree, (p) => {
      p.children = p.children.flatMap((c): RootContent[] => {
        if (c.type === 'html') {
          if (/^\s*<!--[\s\S]*-->\s*$/.test(c.value)) return []
          const text: Text = { type: 'text', value: c.value, position: c.position }
          return [BLOCK.has(p.type) ? { type: 'paragraph', children: [text], position: c.position } : text]
        }
        if (c.type === 'math') return [displayMath(c.value, c.position)]
        if (c.type === 'paragraph' && c.children.length === 1 && c.children[0].type === 'inlineMath'
          && src.slice(c.position?.start.offset ?? 0).startsWith('$$')) {
          return [displayMath(c.children[0].value, c.position)]
        }
        return [c]
      })
    })
  }
}

const LETTER = /\p{L}/u
const LINES = /^(?:p|h[1-6]|td|th)$/
const BOXES = /^(?:ul|ol|blockquote)$/
const wordsIn = (n: HastRoot | ElementContent): string =>
  n.type === 'text' ? n.value : 'children' in n ? n.children.map((c) => wordsIn(c as ElementContent)).join('') : ''

const AS_IS = /^(?:code|pre|a|bdi|ul|ol|table|p|blockquote)$/  // drawn on its own already, or a block with its own turn

/** Commands, paths and dates in a line read from the right, each on its own (ltr.ts); a path that is a link stays with
 *  the words of its command. While you look for something the texts stay whole, for its marks. */
function fromLeft(line: Element) {
  type Part = { nodes: ElementContent[]; left: boolean; link?: boolean }
  const parts = line.children.flatMap((c): Part[] => {
    if (c.type === 'element') {
      const link = c.tagName === 'a' && !RIGHT.test(wordsIn(c))
      if (link) c.properties = { ...c.properties, dir: 'ltr' }
      else if (!AS_IS.test(c.tagName) && !isMath(c)) fromLeft(c)
      return [{ nodes: [c], left: link, link }]
    }
    if (c.type !== 'text') return [{ nodes: [c], left: false }]
    const out: Part[] = []
    let at = 0
    const text = (value: string, left: boolean) => { if (value) out.push({ nodes: [{ type: 'text', value }], left }) }
    for (const [a, b] of ltrRuns(c.value)) {
      text(c.value.slice(at, a), false)
      text(c.value.slice(a, b), true)
      at = b
    }
    text(c.value.slice(at), false)
    return out
  })
  const words = (p?: Part) => p ? p.nodes.map(wordsIn).join('') : ''
  const out: ElementContent[] = []
  for (let i = 0; i < parts.length; i++) {
    let end = i
    // "cat" and the path after it are one command
    while (parts[i].left && (parts[end + 1]?.left || /^ +$/.test(words(parts[end + 1])) && parts[end + 2]?.left)) end += parts[end + 1].left ? 1 : 2
    const run = parts.slice(i, end + 1), nodes = run.flatMap((p) => p.nodes)
    const alone = run.length === 1 && (run[0].link || !turns(words(run[0])))
    if (parts[i].left && !alone) out.push({ type: 'element', tagName: 'bdi', properties: { dir: 'ltr' }, children: nodes })
    else out.push(...nodes)
    i = end
  }
  line.children = out
}

/** Each block of a reply reads the way its own words do: Persian and Arabic from the right, with their list's marks. A
 *  box says its side itself: "auto" doesn't look into the blocks in it. */
export function rehypeDir(options: { find?: boolean } = {}) {
  const each = (n: HastRoot | Element, inRight: boolean) => {
    for (const c of n.children) {
      if (c.type !== 'element') continue
      const words = LINES.test(c.tagName) || BOXES.test(c.tagName) ? wordsIn(c) : ''
      const right = RIGHT.test(LETTER.exec(words)?.[0] ?? '')
      const dir = BOXES.test(c.tagName) ? (right ? 'rtl' : inRight ? 'ltr' : '')
        : words && (inRight || RIGHT.test(words)) ? 'auto' : ''
      if (dir) c.properties = { ...c.properties, dir }
      each(c, dir === 'rtl' || inRight && dir !== 'ltr')
      if (!options.find && LINES.test(c.tagName) && dir || c.tagName === 'li' && !options.find && RIGHT.test(wordsIn(c))) fromLeft(c)
    }
  }
  return (tree: HastRoot) => { if (RIGHT.test(wordsIn(tree))) each(tree, false) }
}

const spotLink = (s: Spot, children: PhrasingContent[]): Link =>
  ({ type: 'link', url: '#', children, data: { hProperties: { dataSpot: JSON.stringify(s) } } })

/** In an agent's reply, paths are links that open in Code: written plainly, as `code`, or as [a link](src/app.py). */
export function remarkSpots() {
  return (tree: Root) => {
    eachParent(tree, (p) => {
      if (p.type === 'link' || p.type === 'linkReference') {
        if (p.type === 'link' && p.url && !/^[a-z][a-z0-9+.-]*:/i.test(p.url)) {
          const s = spot(p.url, true)
          if (s) p.data = { ...p.data, hProperties: { dataSpot: JSON.stringify(s) } }
        }
        return
      }
      p.children = p.children.flatMap((c): RootContent[] => {
        if (c.type === 'inlineCode') {
          const s = spot(c.value, true)
          return s ? [spotLink(s, [c])] : [c]
        }
        if (c.type !== 'text') return [c]
        const found = findPaths(c.value)
        if (!found.length) return [c]
        const out: RootContent[] = []
        let at = 0
        const text = (value: string): Text => ({ type: 'text', value })
        for (const f of found) {
          if (f.at > at) out.push(text(c.value.slice(at, f.at)))
          out.push(spotLink(f.spot, [text(f.text)]))
          at = f.at + f.text.length
        }
        if (at < c.value.length) out.push(text(c.value.slice(at)))
        return out
      })
    })
  }
}

/** How an agent's reply is read. */
export const CHAT_REMARK: NonNullable<Options['remarkPlugins']> = [remarkGfm, remarkMath, remarkTidy, remarkSpots]

const HIT = 'chat-hit rounded-[2px] bg-[rgb(229_165_10/0.4)] text-inherit data-[on]:bg-[rgb(230_97_0/0.6)]'

const classes = (e: Element) => {
  const c = e.properties?.className
  return Array.isArray(c) ? c.map(String) : typeof c === 'string' ? (c as string).split(' ') : []
}

const isMath = (e: Element) => classes(e).includes('language-math')

/** The texts rehypeMarks looks in, one by one: a match never goes over the end of one. */
export function textRuns(node: HastRoot | Element): string[] {
  return node.children.flatMap((c) => c.type === 'text' ? [c.value] : c.type === 'element' && !isMath(c) ? textRuns(c) : [])
}

/** What you look for (the chat's Ctrl+F), marked wherever there is text, math left alone. */
export function rehypeMarks(options: { query: string }) {
  const q = options.query
  return (tree: HastRoot) => {
    if (!q) return
    const walk = (node: HastRoot | Element) => {
      node.children = node.children.flatMap((c): ElementContent[] => {
        if (c.type === 'element') {
          if (!isMath(c)) walk(c)
          return [c]
        }
        if (c.type !== 'text') return c.type === 'doctype' ? [] : [c as ElementContent]
        const parts = splitHits(c.value, q)
        if (parts.length === 1) return [c]
        return parts.flatMap((value, k): ElementContent[] => !value ? [] : k % 2
          ? [{ type: 'element', tagName: 'mark', properties: { className: HIT.split(' ') }, children: [{ type: 'text', value }] }]
          : [{ type: 'text', value } satisfies HastText])
      })
    }
    walk(tree)
  }
}

/** Each block, list item and table row says which source lines it came from (data-line, data-end): Split keeps the
 *  page in step with the editor, and marks the block the cursor is in. */
export function rehypeLines() {
  return (tree: HastRoot) => {
    const mark = (e: Element) => {
      const p = e.position
      if (!p) return
      e.properties = { ...e.properties, dataLine: p.start.line, dataEnd: p.end.line }
    }
    const walk = (node: HastRoot | Element, top: boolean) => {
      for (const c of node.children) {
        if (c.type !== 'element') continue
        if (top || c.tagName === 'li' || c.tagName === 'tr') mark(c)
        walk(c, false)
      }
    }
    walk(tree, true)
  }
}
