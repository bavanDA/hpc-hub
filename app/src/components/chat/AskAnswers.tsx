// What an agent asks, whole, and the ways to answer it (ChatView's question card). An answer names the question it was
// given to (ask.id), and the backend refuses it once another shows. A Yes to something whose start is missing here
// waits until you opened the terminal, where all of it is (agents/chat_ask.py).
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

import { t } from '../../i18n'
import { useToast } from '../useToast'
import type { Ask } from './model'
import { lookBegan } from './useChat'

export type Pressed = { pressed: boolean; changed?: boolean; sent?: boolean } | null

const STILL_MS = 3000  // the agent had this long after a pick landed: a look begun later still shows the question

/** May the buttons come back? Only once the pick has landed (landed 0: still on its way, however slow the link) and a
 * look begun well after it shows the same question: a second press would answer the next one. */
export const backAgain = (landed: number, look: number) => landed > 0 && look >= landed + STILL_MS

export function AskDetail({ ask, phone }: { ask: Ask; phone: boolean }) {
  const box = useRef<HTMLPreElement>(null)
  const [over, setOver] = useState(false)
  useLayoutEffect(() => { const b = box.current; if (b) setOver(b.scrollHeight > b.clientHeight + 1) }, [ask.detail])
  return (
    <>
      {ask.cut ? <p role="note" className="m-0 text-sm font-medium">{phone ? t('terminals.chat.view.cutPhone')
        : ask.cut > 0 ? t('terminals.chat.view.cutLines', { n: ask.cut }) : t('terminals.chat.view.cutSome')}</p> : null}
      {ask.detail && <pre ref={box} tabIndex={0} className={`m-0 overflow-auto rounded-lg bg-inset px-3 py-2 font-mono text-[12.5px] whitespace-pre-wrap [overflow-wrap:anywhere] ${ask.permission ? 'max-h-[45vh]' : 'max-h-40'}`}>{ask.detail}</pre>}
      {ask.detail && over && <span className="text-xs text-dim">{t('terminals.chat.view.scrollAll', { n: ask.detail.split('\n').length })}</span>}
    </>
  )
}

export function AskAnswers({ ask, tabKey, who, phone, looked, press, write, fail }: { ask: Ask; tabKey: string; who: string
  phone: boolean
  looked: boolean  // you opened the terminal while this question showed
  press: (key: string, ask: string | undefined, looked: boolean) => Promise<Pressed>
  write: (key: string, text: string, ask?: string) => Promise<Pressed>
  fail: (e: Error) => void }) {
  const toast = useToast()
  // your pick shows at once, and the buttons can't be pressed again; the card goes when the agent's screen moves on
  const [answered, setAnswered] = useState<{ label: string; landed: number } | null>(null)
  const [checking, setChecking] = useState(0)  // boxes on their way: what is sent must be what you see
  const [words, setWords] = useState<{ key: string; text: string } | null>(null)
  useEffect(() => {
    if (!answered?.landed) return
    const timer = setInterval(() => { if (backAgain(answered.landed, lookBegan(tabKey))) setAnswered(null) }, 250)
    return () => clearInterval(timer)
  }, [answered, tabKey])
  const refused = (r: Pressed) => {
    if (r?.changed) toast(t('terminals.chat.view.questionChanged', { who }))
    return !!r?.changed
  }
  const send = (label: string, go: () => Promise<Pressed>) => {
    setAnswered({ label, landed: 0 })
    go().then((r) => setAnswered(refused(r) ? null : { label, landed: Date.now() }))
      .catch((e) => { setAnswered(null); fail(e) })
  }
  const check = (go: () => Promise<Pressed>) => {
    setChecking((n) => n + 1)
    go().then(refused).catch(fail).finally(() => setChecking((n) => n - 1))
  }
  const pick = (o: Ask['options'][number]) => {
    if (o.type) { setWords({ key: o.key, text: '' }); return }
    const go = () => press(o.key, ask.id, looked)
    if (o.checked !== undefined) check(go)
    else send(o.label, go)
  }
  const sendWords = () => {
    if (!words?.text.trim()) return
    const { key, text } = words
    const go = () => write(key, text, ask.id)
    setWords(null)
    const back = (e: unknown) => { setWords({ key, text }); throw e }  // not taken: your words stay here
    if (ask.options.find((o) => o.key === key)?.checked !== undefined) check(() => go().catch(back))
    else send(text.trim(), () => go().catch(back))
  }
  if (answered) return (
    <div className={`flex items-center gap-2 text-sm text-dim${phone ? ' min-h-12' : ''}`} role="status">
      <span className="size-2 animate-pulse rounded-full bg-[var(--color-orange)]" />{t('terminals.chat.view.sent', { answer: answered.label })}
    </div>
  )
  return (
    <div className={`flex flex-col ${phone ? 'gap-2' : 'gap-1.5'}`}>
      {ask.options.map((o) => {
        const unread = !!o.look && (phone || !looked)
        const box = o.checked !== undefined
        return words?.key === o.key ? (
          <form key={o.key} className="flex gap-2" onSubmit={(e) => { e.preventDefault(); sendWords() }}>
            <input autoFocus value={words.text} aria-label={t('terminals.chat.view.yourWords')} placeholder={t('terminals.chat.view.yourWords')}
              onChange={(e) => setWords({ key: o.key, text: e.target.value })}
              onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); setWords(null) } }}
              className={`min-w-0 flex-1 rounded-lg border border-line-strong bg-window px-3 ${phone ? 'min-h-12' : 'py-2 text-sm'}`} />
            <button type="submit" disabled={!words.text.trim()} className={`rounded-lg border border-line-strong bg-window px-3 hover:bg-hover disabled:opacity-60 ${phone ? 'min-h-12' : 'text-sm'}`}>{t('terminals.chat.view.sendWords')}</button>
          </form>
        ) : (
          <button key={o.key} onClick={() => pick(o)} disabled={unread || (!!o.done && checking > 0)}
            title={unread && !phone ? t('terminals.chat.view.readFirst') : undefined}
            {...(box ? { role: 'checkbox', 'aria-checked': o.checked } : {})}
            className={`rounded-lg border border-line-strong bg-window px-3 text-left hover:bg-hover disabled:cursor-default disabled:opacity-60 ${phone
              ? 'min-h-12 py-2.5 active:bg-pressed' : 'py-2 text-sm'}`}>
            {box ? <span aria-hidden className="mr-2">{o.checked ? '☑' : '☐'}</span>
              : /^\d$/.test(o.key) && <span className="mr-2 text-dim">{o.key}</span>}{o.label}</button>
        )
      })}
    </div>
  )
}
