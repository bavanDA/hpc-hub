// Mounted once in each app: the question about a name that is taken (taken.ts). One name at a time, with a box to give
// all the others the same answer. The phone wraps it for Android's Back.
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { t, tn } from '../../i18n'
import { Button } from '../ui/Button'
import { OnTop } from '../ui/OnTop'
import { useEscape } from '../ui/useEscape'
import { answered, onQuestion, tooSoon, type Answer, type Question } from './taken'

export function TakenDialog({ q }: { q: Question }) {
  const [got, setGot] = useState<Record<string, Answer>>({})
  const [at, setAt] = useState(0)
  const [rest, setRest] = useState(false)
  const { done } = q
  const close = useCallback(() => done(null), [done])
  useEscape(close)
  const it = q.there[at]
  const more = q.count - at - 1
  const asked = useRef(-Infinity)  // when the question changed to the next name, in place
  const pick = (a: Answer) => {
    if (tooSoon(asked.current, performance.now())) return
    const now = answered(q, got, at, a, rest)
    if (rest || at + 1 >= q.there.length) { done(now); return }
    setGot(now.answers)
    setAt(at + 1)
    asked.current = performance.now()
  }
  return (
    <OnTop>
      <div className="dialog-scrim fixed inset-0 z-50 grid place-items-center bg-scrim p-4">
        <div role="alertdialog" aria-modal="true" aria-labelledby="taken-title" aria-describedby="taken-text"
          className="dialog-in max-h-full w-[480px] max-w-full overflow-y-auto rounded-xl bg-window p-5 shadow-[var(--shadow-dialog)]">
          <h2 id="taken-title" className="text-lg font-semibold [overflow-wrap:anywhere]">
            {t('code.files.taken.title', { name: it.name })}</h2>
          <p id="taken-text" className="mt-2 text-base text-dim">
            {t(it.folder ? 'code.files.taken.folder' : 'code.files.taken.file')}</p>
          {more > 0 && (
            <label className="mt-4 flex min-h-9 items-center gap-2 text-base">
              <input type="checkbox" checked={rest} onChange={(e) => setRest(e.target.checked)} className="size-4 accent-accent" />
              {tn('code.files.taken.forAll', more)}
            </label>
          )}
          {/* four buttons: on a phone they wrap */}
          <div className="mt-5 flex flex-wrap justify-end gap-2">
            <Button kind="ghost" onClick={close}>{t('common.cancel')}</Button>
            <Button onClick={() => pick('skip')}>{t(it.folder ? 'code.files.taken.skipFolder' : 'code.files.taken.skipFile')}</Button>
            <Button onClick={() => pick('replace')}>{t('code.files.taken.replace')}</Button>
            <Button autoFocus kind="primary" onClick={() => pick('keep')}>{t('code.files.taken.keep')}</Button>
          </div>
        </div>
      </div>
    </OnTop>
  )
}

export function TakenHost({ wrap = (n) => n }: { wrap?: (dialog: ReactNode, close: () => void) => ReactNode }) {
  const [q, setQ] = useState<Question | null>(null)
  const [n, setN] = useState(0)  // each question starts fresh
  useEffect(() => onQuestion((next) => { setQ(next); setN((x) => x + 1) }), [])
  return q && wrap(<TakenDialog key={n} q={q} />, () => q.done(null))
}
