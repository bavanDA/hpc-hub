// The dictionary card for a word clicked in the chat (Settings, Dictionary): what it means, how it sounds. The same
// lookup as the PDF reader's dictionary.
import { Volume2, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { hear } from '../pdf/lookUp'
import { Meanings } from '../pdf/Meanings'
import { useEntry } from '../pdf/useEntry'
import { t } from '../../i18n'
import { Spinner } from '../ui/Spinner'
import { place } from './words'

export type WordPick = { word: string; rect: DOMRect }

export function WordCard({ pick, box, onClose }: { pick: WordPick; box: HTMLElement; onClose: () => void }) {
  const entry = useEntry(pick.word)
  const [saying, setSaying] = useState('')
  const card = useRef<HTMLDivElement>(null)
  const say = () => {
    setSaying('…')
    hear(entry?.word || pick.word, '').then(() => setSaying('')).catch((e: Error) => setSaying(e.message))
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); onClose() } }
    const away = (e: PointerEvent) => { if (!card.current?.contains(e.target as Node)) onClose() }
    window.addEventListener('keydown', key, true)  // before the chat's own Escape (it stops the agent)
    window.addEventListener('pointerdown', away, true)
    return () => { window.removeEventListener('keydown', key, true); window.removeEventListener('pointerdown', away, true) }
  }, [onClose])
  const b = box.getBoundingClientRect()
  const at = place({ left: pick.rect.left - b.left, top: pick.rect.top - b.top, bottom: pick.rect.bottom - b.top },
    { width: b.width, height: b.height })
  const sound = entry?.respelling || entry?.phonetic
  return (
    <div ref={card} role="dialog" aria-label={t('terminals.chat.word.label', { word: pick.word })} data-no-dictionary
      style={{ position: 'absolute', ...at }}
      className="on-top chat-fade z-30 flex flex-col overflow-hidden rounded-xl border border-line-strong bg-window
        shadow-[var(--shadow-menu)]">
      <header className="flex shrink-0 items-start gap-2 px-4 pt-3 pb-3">
        <div className="min-w-0 flex-1">
          <h2 className="text-lg font-semibold break-words">{entry?.word || pick.word}</h2>
          {sound && <p className="text-sm break-words text-dim">{sound}</p>}
          {saying && saying !== '…' && <p className="text-sm text-bad">{saying}</p>}
        </div>
        <button aria-label={t('terminals.chat.word.hear')} title={t('terminals.chat.word.hear')} onClick={say} disabled={saying === '…'}
          className="grid size-8 shrink-0 place-items-center rounded-full border border-line-strong hover:bg-hover
            active:bg-pressed disabled:opacity-50">
          {saying === '…' ? <Spinner size={14} /> : <Volume2 size={15} />}</button>
        <button aria-label={t('common.close')} title={t('common.close')} onClick={onClose}
          className="grid size-8 shrink-0 place-items-center rounded-md text-dim hover:bg-hover active:bg-pressed">
          <X size={15} /></button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto text-sm"><Meanings entry={entry} pad="px-4" /></div>
    </div>
  )
}
