import type { ReactNode } from 'react'

import { EButton } from './EButton'
import { EDialog } from './EDialog'

/** onKeep: the keep button does something too, which closing the window doesn't. cancel: a third button, first,
 *  for a question with two answers that both act; it and closing the window run onCancel (after onClose). */
export function ConfirmDialog({ title, text, keep, confirm, danger = false, onConfirm, onKeep, onClose, cancel,
  onCancel }: {
  title: string; text?: ReactNode; keep: string; confirm: string; danger?: boolean; onConfirm: () => void
  onKeep?: () => void; onClose: () => void; cancel?: string; onCancel?: () => void
}) {
  const dismiss = onCancel ? () => { onClose(); onCancel() } : onClose
  // three buttons may not fit a phone on one line each: the answers wrap their words
  const answer = cancel ? 'min-w-0 flex-1 !shrink !whitespace-normal' : 'flex-1'
  return (
    <EDialog title={title} width={cancel ? 520 : 440} onClose={dismiss} actions={<>
      {cancel && <EButton autoFocus kind="quiet" onClick={dismiss}>{cancel}</EButton>}
      <EButton autoFocus={!cancel} className={answer} onClick={() => { onClose(); onKeep?.() }}>{keep}</EButton>
      <EButton kind={danger ? 'danger' : 'primary'} className={answer}
        onClick={() => { onClose(); onConfirm() }}>{confirm}</EButton>
    </>}>
      {text && <div className="flex flex-col gap-2 px-5 pb-2 text-dim">{text}</div>}
    </EDialog>
  )
}
