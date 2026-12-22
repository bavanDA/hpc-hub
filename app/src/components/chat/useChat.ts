// One Claude or ChatGPT tab's chat while it is shown: the conversation read on from where the last read stopped, and what
// waits on you, every couple of seconds. Kept per tab, so switching to the terminal and back loses nothing.
import { useCallback, useEffect, useState } from 'react'

import { call } from '../../rpc'
import { chatRead } from '../terminals/pageBar'
import type { Tab } from '../terminals/tabs'
import { chatAgentOf } from './agents'
import { COMMANDS, type BeforeAnswer, type Mode, type ReadAnswer, type Screen } from './model'
import { empty, merge, older, sameScreen, type State } from './state'

const EVERY_MS = 1500
// after you press something (an answer, Esc, a message) the screen changes within a moment: look again at once and
// then often for a while, and never let a look that began before the press put the old screen back (2026-12-01:
// picking an answer took 2 to 4 s to show, as the question stayed until the next look, or the one after)
const SOON_MS = 250
const SOON_FOR_MS = 4000
const acted = new Map<string, number>()  // tab key -> when you last pressed something
const soonUntil = new Map<string, number>()
const kicks = new Map<string, () => void>()  // tab key -> look now
const NEW_FILE_MS = 60_000  // after /clear, how long a newer file in the folder is taken as this chat's
const reading = new Set<string>()  // tab keys reading back from before their first event, one read at a time

const states = new Map<string, State>()

export const chatState = (key: string) => {
  let s = states.get(key)
  if (!s) { s = empty(); states.set(key, s) }
  return s
}

export function useChat(tab: Tab, shown: boolean) {
  const [state, setState] = useState<State>(() => chatState(tab.key))
  const put = useCallback((next: State) => { states.set(tab.key, next); setState(next) }, [tab.key])
  // goes up once each time the chat is shown, as its first read lands: what comes after that arrives while you
  // watch (arrivals.ts). The state can't tell: a read that found nothing new leaves it as it was
  const [landed, setLanded] = useState(0)
  const where = { cluster: tab.cluster, session: tab.session, node: tab.node }

  useEffect(() => {
    if (!shown || tab.ended) return
    let stop = false
    let timer: ReturnType<typeof setTimeout>
    let busy = false
    let again = false
    let first = true
    const tick = async () => {
      if (busy) { again = true; return }  // one look at a time; a press during one asks for another right after
      busy = true
      const began = Date.now()
      const s = chatState(tab.key)
      const since = s.since && Date.now() - s.since < NEW_FILE_MS ? s.since / 1000 : 0
      try {
        const [r, screen] = await Promise.all([
          call<ReadAnswer>('chat.read', { cluster: tab.cluster, session: tab.session, file: s.file,
            offset: s.offset, since, node: tab.node }),  // node: Antigravity's chat is read where it runs
          call<Screen>('chat.screen', { cluster: tab.cluster, session: tab.session, node: tab.node }),
        ])
        if (stop) return
        const stale = began < (acted.get(tab.key) ?? 0)  // the screen from before your press: not that one
        const now = chatState(tab.key)
        const next = merge(now, r)
        const shows = stale ? now.screen : sameScreen(now.screen, screen)
        put(shows === next.screen ? next : { ...next, screen: shows })  // the same state: nothing is drawn again
        if (first) { first = false; setLanded((n) => n + 1) }
        chatRead(tab, now.events, next.events, next.cwd)  // a page it just wrote or named: the page bar
      } catch (e) {
        if (!stop) put({ ...chatState(tab.key), error: e instanceof Error ? e.message : String(e) })
      }
      busy = false
      if (stop) return
      clearTimeout(timer)
      const soon = again || Date.now() < (soonUntil.get(tab.key) ?? 0)
      again = false
      timer = setTimeout(tick, soon ? SOON_MS : document.hidden ? EVERY_MS * 4 : EVERY_MS)
    }
    kicks.set(tab.key, () => { clearTimeout(timer); void tick() })
    void tick()
    return () => { stop = true; clearTimeout(timer); kicks.delete(tab.key) }
  }, [shown, tab, tab.key, tab.cluster, tab.session, tab.node, tab.ended, put])

  /** Typed into Claude as one paste, then Enter, as if you typed it in the terminal; what was in Claude's input box
   * is cleared first (chat.send), so your message never runs into it. */
  const send = async (text: string) => {
    await pressed(tab.key, () => call('chat.send', { ...where, text }))
    const commands = chatAgentOf(tab.session)?.commands ?? COMMANDS
    if (commands.find((c) => c.newChat && text.trim().startsWith(c.name))) {
      put({ ...chatState(tab.key), since: Date.now() })
    }
  }
  const key = (k: string) => pressed(tab.key, () => call('chat.key', { ...where, key: k }))
  /** Empties the agent's input box, sending nothing (chat.clear). */
  const clear = () => pressed(tab.key, () => call('chat.clear', where))
  /** Esc on a menu of the agent's own, only while it still shows (chat.close_menu). */
  const closeMenu = () => pressed(tab.key, () => call('chat.close_menu', where))
  /** Esc only while Claude works: a second Esc on an idle Claude opens its rewind menu. */
  const stop = () => pressed(tab.key, () => call('chat.stop', where))
  const background = () => pressed(tab.key, () => call('chat.background', where))
  const mode = async (m: Mode) => {
    const screen = await call<Screen>('chat.mode', { ...where, mode: m })
    put({ ...chatState(tab.key), screen })
  }
  /** What came before the earliest message shown, when you scroll to the top (2026-12-15: "if the user scrolls
   * up, it should fetch the previous chats"). One read at a time; nothing once the file's start is held. */
  const [readingBack, setReadingBack] = useState(false)
  const earlier = async () => {
    const s = chatState(tab.key)
    if (!s.file || s.start <= 0 || reading.has(tab.key)) return
    reading.add(tab.key)
    setReadingBack(true)
    try {
      const r = await call<BeforeAnswer>('chat.read_before', { cluster: tab.cluster, session: tab.session, file: s.file,
        before: s.start })
      put(older(chatState(tab.key), r, { file: s.file, before: s.start }))
    } catch (e) {
      put({ ...chatState(tab.key), error: e instanceof Error ? e.message : String(e) })
    } finally {
      reading.delete(tab.key)
      setReadingBack(false)
    }
  }

  return { state, landed, send, key, clear, closeMenu, stop, background, mode, earlier, readingBack }
}

/** A press in the session: looks that began before it landed are stale, and the chat looks again at once and then
 * often for a few seconds. */
export async function pressed<T>(key: string, press: () => Promise<T>): Promise<T> {
  acted.set(key, Date.now())
  soonUntil.set(key, Date.now() + SOON_FOR_MS)
  try {
    return await press()
  } finally {
    acted.set(key, Date.now())  // it has landed now: only a look from here on shows the new screen
    kicks.get(key)?.()
  }
}
