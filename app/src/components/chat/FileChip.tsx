// A file pasted into the chat, by its name: above the box while it goes up (with how much of it has) and while you
// write, and in your messages after. A click shows it (FileView.tsx).
import { FileText, Loader2, X } from 'lucide-react'

import { t } from '../../i18n'

export function FileChip({ name, busy = false, percent = 0, onOpen, onRemove }: { name: string; busy?: boolean
  percent?: number; onOpen?: () => void; onRemove?: () => void }) {
  const Icon = busy ? Loader2 : FileText
  const body = <>
    <Icon size={15} className={`shrink-0 text-dim ${busy ? 'animate-spin' : ''}`} />
    <span className="min-w-0 truncate">{name}</span>
    {busy && <span className="shrink-0 text-dim tabular-nums">{percent}%</span>}
  </>
  const label = t('terminals.chat.file.open', { name })
  return (
    <span className="relative inline-flex h-9 max-w-full min-w-0 items-center overflow-hidden rounded-lg border border-line-strong bg-control text-sm">
      {onOpen && !busy ? <button type="button" onClick={onOpen} title={label} aria-label={label}
        className="flex h-full min-w-0 items-center gap-1.5 px-2.5 hover:bg-hover">{body}</button>
        : <span title={name} aria-busy={busy} className="flex min-w-0 items-center gap-1.5 px-2.5">{body}</span>}
      {onRemove && <button type="button" onClick={onRemove} aria-label={t('terminals.chat.file.remove', { name })}
        className="grid size-8 shrink-0 place-items-center rounded-lg text-dim hover:text-fg"><X size={14} /></button>}
      {busy && <span role="progressbar" aria-label={name} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}
        className="absolute bottom-0 left-0 h-0.5 bg-accent transition-[width] duration-200" style={{ width: `${percent}%` }} />}
    </span>
  )
}
