// The chat's rows, only those near the screen in the page (rowWindow.ts says which, and why).
import { useEffect, useImperativeHandle, useLayoutEffect, useMemo, useReducer, useRef, type ReactNode, type Ref, type RefObject } from 'react'
import { flushSync } from 'react-dom'

import { kept, placeOf, type Place } from './keepPlace'
import { itemText, type Item } from './model'
import type { PromptSpot } from './promptJump'
import { between, guess, holds, joined, topsOf, type Run } from './rowWindow'

const NEAR_VIEWS = 8  // a jump up to this many views away draws the rows on its way, so it can be a smooth scroll
const FALLBACK_VIEW = 900  // before the list has a height
const ROUNDS = 20  // draws in one go at most, each for what the one before measured; the rest waits for the next frame

export type RowsHandle = {
  /** Your messages, with where each begins in what scrolls, drawn or not. */
  prompts: () => PromptSpot[]
  /** Draw that row now, then call back with it; near: every row on the way there is drawn and measured too. */
  reveal: (id: string, then: (row: HTMLElement, near: boolean) => void) => boolean
  /** Draw the end, then call back. */
  revealEnd: (then: () => void) => void
  /** The selected text when some of it is in rows that are not in the page; null: the browser's own is whole. */
  picked: () => string | null
}

type Goal = { id: string; near: boolean; then: (row: HTMLElement, near: boolean) => void }

/** follows: at the end, so the end is drawn wherever the view is; gliding: a smooth scroll of ours is on its way (its
 * place is not corrected, which would stop it); more: there are earlier messages, not read yet; onMoved: the view was
 * moved to stay on its row; onDrawn: the rows in the page may have changed. */
export function Rows({ ref, items, shown, follows, gliding, more, draw, onMoved, onDrawn }: {
  ref: Ref<RowsHandle>; items: Item[]; shown: boolean
  follows: RefObject<boolean>; gliding: RefObject<boolean>; more: boolean
  draw: (it: Item, still: boolean) => ReactNode; onMoved: (by: number) => void; onDrawn: () => void }) {
  const box = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLElement | null>(null)  // what scrolls, around the rows (data-list)
  const [, again] = useReducer((n: number) => n + 1, 0)
  const tall = useRef(new Map<string, number>())  // as drawn, else as guessed
  const place = useRef<Place | null>(null)
  const drawn = useRef<Run[]>([])
  const goal = useRef<Goal | null>(null)
  const onWay = useRef<Run | null>(null)  // the rows to a jump's goal, drawn once to be measured
  const aim = useRef<string | null>(null)  // where the last jump went: stays drawn until the next one
  const still = useRef(new Set<string>())  // came in or went while out of the page: no rise when it is drawn (again)
  const rounds = useRef(0)  // draws since there was enough in the page
  const last = useRef<{ items: Item[]; scrollTop: number; shown: boolean }>({ items: [], scrollTop: 0, shown })

  const index = useMemo(() => new Map(items.map((it, i) => [it.id, i])), [items])
  const sums = useRef<{ items: Item[]; tops: Float64Array } | null>(null)  // null once a height changed
  const tops = () => {
    if (sums.current?.items !== items) {
      sums.current = { items, tops: topsOf(items, (it) => {
        let h = tall.current.get(it.id)
        if (h === undefined) { h = guess(it); tall.current.set(it.id, h) }
        return h
      }) }
    }
    return sums.current.tops
  }

  const viewHeight = () => list.current?.clientHeight || FALLBACK_VIEW
  /** The top of the view, from the first row's top: where it will be once the view is back on its row. */
  const viewTop = () => {
    const i = place.current ? index.get(place.current.id) : undefined
    return !list.current || i === undefined ? null : tops()[i] + list.current.scrollTop - place.current!.at
  }
  /** The rows to have in the page, with this much more above and below the view. */
  const wanted = (extra: number): Run[] => {
    const at = tops(), n = items.length, h = viewHeight(), top = viewTop()
    const end = { from: between(at, at[n] - h - extra, at[n]).from, to: n }
    if (top === null) return [end]
    const view = between(at, top - extra, top + h + extra)
    return !follows.current ? [view] : gliding.current ? [view, end] : [end]
  }
  /** Rows that stay in the page wherever the view is. */
  const pinned = (): Run[] => {
    const out: Run[] = []
    const rowOf = (node: Node | null | undefined) => {
      const el = node instanceof Element ? node : node?.parentElement
      const row = el && box.current?.contains(el) ? el.closest<HTMLElement>('[data-row]') : null
      return row ? index.get(row.dataset.row!) : undefined
    }
    if (onWay.current) out.push(onWay.current)
    const aimed = aim.current === null ? undefined : index.get(aim.current)
    if (aimed !== undefined) out.push({ from: aimed, to: aimed + 1 })
    const focused = rowOf(document.activeElement)  // and the ones beside it, for Tab and Shift+Tab
    if (focused !== undefined) out.push({ from: focused - 2, to: focused + 3 })
    // selected text is copied from the page: its first and last row, and all between them
    const sel = window.getSelection()
    if (!sel?.anchorNode || !box.current) return out
    const a = rowOf(sel.anchorNode), b = rowOf(sel.focusNode)
    if (a !== undefined && b !== undefined) out.push({ from: Math.min(a, b), to: Math.max(a, b) + 1 })
    else if (a !== undefined || b !== undefined) {  // it goes on past the rows: a question below, a note above
      const row = (a ?? b)!, other = a === undefined ? sel.anchorNode : sel.focusNode
      const below = !!other && !!(box.current.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING)
      out.push(below ? { from: row, to: items.length } : { from: 0, to: row + 1 })
    }
    return out
  }

  /** How far down the first row begins in what scrolls. */
  const above = () => box.current!.getBoundingClientRect().top - list.current!.getBoundingClientRect().top + list.current!.scrollTop
  const remember = () => { place.current = placeOf(items, tops(), list.current!.scrollTop, above()) }
  const covered = (extra: number) => wanted(extra).every((r) => holds(drawn.current, r))

  /** The page as it is now: measure the rows in it, put the view back on its row, and draw more if that isn't enough. */
  const settle = () => {
    const el = list.current, here = box.current
    if (!el?.clientHeight || !here) return  // not on screen: nothing has a size
    for (const row of Array.from(here.children) as HTMLElement[]) {
      const id = row.dataset.row
      const h = id === undefined ? 0 : row.getBoundingClientRect().height
      if (id === undefined || Math.abs((tall.current.get(id) ?? 0) - h) < 0.1) continue
      tall.current.set(id, h)
      sums.current = null
    }
    if (!place.current || !index.has(place.current.id) || gliding.current) {
      if (!follows.current || gliding.current) remember()
    } else {
      const by = kept(place.current, index, tops(), above())
      if (Math.abs(by) >= 1) {
        // rows that turned out shorter: the web view has cut the view to the new end already, and by would count that
        // twice. Only then, else a scroll of yours that no event told of yet would be taken back
        const end = el.scrollHeight - el.clientHeight, cut = by < 0 && el.scrollTop >= end - 1
        if (!cut) el.scrollTop += by
        else if (!follows.current && el.scrollTop < last.current.scrollTop) el.scrollTop = last.current.scrollTop + by
        place.current = { ...place.current, at: place.current.at + by }
        onMoved(by)
      }
    }
    last.current.scrollTop = el.scrollTop
    const to = goal.current
    if (to) {
      goal.current = null
      onWay.current = null
      const row = (Array.from(here.children) as HTMLElement[]).find((x) => x.dataset.row === to.id)
      if (row) to.then(row, to.near)
    }
    if (!items.length || covered(viewHeight() / 2)) rounds.current = 0
    else if (++rounds.current <= ROUNDS) again()
    else requestAnimationFrame(() => { rounds.current = 0; again() })
    onDrawn()
  }
  const scrolled = () => {
    const el = list.current
    if (!el?.clientHeight || !box.current || !items.length) return
    remember()
    last.current.scrollTop = el.scrollTop
    if (!covered(0)) flushSync(again)  // a drag on the bar, a jump: never an empty view
    else if (!covered(viewHeight() / 2)) again()
  }
  const now = useRef({ settle, scrolled })

  // guesses far too tall: by their numbers one more row is enough each time, so it takes twice as many instead
  const pad = rounds.current > 2 ? 2 ** (rounds.current - 2) : 0
  const runs = joined([...wanted(viewHeight()).map((r) => ({ from: r.from - pad, to: r.to + pad })), ...pinned()], items.length)
  useLayoutEffect(() => {
    list.current ??= box.current!.closest<HTMLElement>('[data-list]')
    now.current = { settle, scrolled }
    const inPage = new Set<string>()
    for (const r of runs) for (let i = r.from; i < r.to; i++) inPage.add(items[i].id)
    const was = last.current.items
    for (const r of drawn.current) for (let i = r.from; i < r.to; i++) if (!inPage.has(was[i].id)) still.current.add(was[i].id)
    const newest = was.at(-1)?.id
    for (let i = items.length - 1; i >= 0 && items[i].id !== newest; i--) if (!inPage.has(items[i].id)) still.current.add(items[i].id)
    last.current.items = items
    drawn.current = runs
    // back on screen: the web view may have dropped where it was while the chat had no size
    if (shown && !last.current.shown && !follows.current && list.current) list.current.scrollTop = last.current.scrollTop
    last.current.shown = shown
    settle()
  })
  useEffect(() => {
    const el = list.current
    if (!el || !shown) return
    const onScroll = () => now.current.scrolled()
    el.addEventListener('scroll', onScroll, { passive: true })
    return () => el.removeEventListener('scroll', onScroll)
  }, [shown])
  useLayoutEffect(() => {
    if (typeof ResizeObserver === 'undefined') return
    const grew = new ResizeObserver(() => now.current.settle())  // a card opened, a picture came, the window's width
    grew.observe(box.current!)
    grew.observe(list.current!)
    return () => grew.disconnect()
  }, [])

  useImperativeHandle(ref, () => ({
    prompts: () => {
      const at = tops(), down = above()
      return items.flatMap((it, i) => it.kind === 'user' ? [{ id: it.id, top: down + at[i] }] : [])
    },
    reveal: (id, then) => {
      const i = index.get(id)
      if (i === undefined) return false
      const at = tops(), h = viewHeight(), top = viewTop() ?? at[items.length] - h
      const near = Math.abs(at[i] - top) < NEAR_VIEWS * h
      // with what the view needs above and below it there, so nothing on the way is measured (and moves) mid-scroll
      onWay.current = between(at, (near ? Math.min(at[i], top) : at[i]) - 2 * h, (near ? Math.max(at[i], top) : at[i]) + 2 * h)
      aim.current = id
      goal.current = { id, near, then }
      again()
      return true
    },
    revealEnd: (then) => {
      const id = items.at(-1)?.id
      if (id === undefined) { then(); return }
      goal.current = { id, near: true, then }
      again()
    },
    picked: () => {
      const sel = window.getSelection()
      if (!sel?.rangeCount || sel.isCollapsed || !box.current) return null
      const parts = Array.from(box.current.children) as HTMLElement[]
      if (!parts.some((x) => x.dataset.gap && sel.containsNode(x))) return null
      const texts: string[] = []
      for (const part of parts) {
        if (!sel.containsNode(part, true)) continue
        if (part.dataset.gap) {
          const [from, to] = part.dataset.gap.split('-').map(Number)
          for (let i = from; i < to; i++) texts.push(itemText(items[i]))
        } else if (sel.containsNode(part)) texts.push(itemText(items[index.get(part.dataset.row!)!]))
        else {
          const range = sel.getRangeAt(0).cloneRange()
          if (!part.contains(range.startContainer)) range.setStartBefore(part)
          if (!part.contains(range.endContainer)) range.setEndAfter(part)
          texts.push(range.toString())
        }
      }
      return texts.filter((x) => x.trim()).join('\n\n')
    },
  }))

  const at = tops()
  const gap = (from: number, to: number) => from < to &&
    <div key={`gap-${from}`} data-gap={`${from}-${to}`} aria-hidden style={{ height: at[to] - at[from] }} />
  return (
    <div ref={box} role="list" className={items.length ? '-mb-3.5' : 'hidden'}>
      {runs.flatMap((r, k) => [
        gap(k ? runs[k - 1].to : 0, r.from),
        ...items.slice(r.from, r.to).map((it, i) => (  // a screen reader hears where it is in the whole chat
          <div key={it.id} data-row={it.id} role="listitem" aria-posinset={r.from + i + 1} aria-setsize={more ? -1 : items.length}
            className="flex flex-col pb-3.5">{draw(it, still.current.has(it.id))}</div>
        )),
      ])}
      {gap(runs.at(-1)?.to ?? 0, items.length)}
    </div>
  )
}
