import { call } from '../../rpc'
import type { Tab } from './tabs'

type Drawn = { text: string; up: number; right: number; asks: boolean }

/** The demo's Terminal view of an agent's tab: the same chat as its Chat view, drawn again as it goes on. What you type
 *  goes into the same chat; 1 to 3 answer the question. */
export function demoAgent(tab: Tab) {
  const { term } = tab
  let typed = '', was = '', asks = false
  const draw = async () => {
    const d = await call<Drawn>('demo.terminal', { session: tab.session, cols: term.cols, typed })
    asks = d.asks
    if (d.text === was) return
    was = d.text
    term.write(`\x1b[2J\x1b[3J\x1b[H${d.text}${d.up ? `\x1b[${d.up}A\r\x1b[${d.right}C` : ''}`)
  }
  const again = () => { draw().catch(() => {}) }  // quiet: the demo's own answer, drawn again in a second
  again()
  setInterval(() => { if (tab.el.isConnected) again() }, 1000)
  term.onData((d) => {
    if (asks) {
      if (/^[1-3]$/.test(d)) void call('chat.key', { session: tab.session, key: d }).then(again)
      return
    }
    if (d.startsWith('\x1b')) return
    for (const ch of d) {
      if (ch === '\r') {
        if (typed.trim()) void call('chat.send', { session: tab.session, text: typed })
        typed = ''
      } else if (ch === '\x7f') typed = typed.slice(0, -1)
      else if (ch >= ' ') typed += ch
    }
    again()
  })
}
