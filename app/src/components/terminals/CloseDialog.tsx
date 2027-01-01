import { useState } from 'react'

import { t, tn } from '../../i18n'
import { AlertDialog } from '../ui/AlertDialog'
import { isOver, type RowData } from './rows'

/** Before closing running sessions: ended ones only leave the list; running ones stop only when you say so. */
export function CloseDialog({ rows, onClose, onAct }:
  { rows: RowData[]; onClose: () => void; onAct: (rows: RowData[]) => void }) {
  const over = rows.filter(isOver)
  const running = rows.filter((r) => !isOver(r))
  const [stop, setStop] = useState(!over.length)
  const what = stop ? rows : over
  return (
    <AlertDialog title={tn('terminals.many.title', rows.length)} keep={t('terminals.many.keep')} danger={stop}
      act={tn(stop ? 'terminals.many.actStop' : 'terminals.many.act', what.length)} onClose={onClose} onAct={() => onAct(what)}>
      {over.length > 0 && <p>{tn('terminals.many.over', over.length)}</p>}
      <p>{tn('terminals.many.running', running.length)}</p>
      <ul className="max-h-40 list-disc overflow-auto pl-5 text-sm">
        {running.map((r) => <li key={r.key}>{r.s.title}</li>)}</ul>
      {over.length > 0 && (
        <label className="flex items-center gap-2 pt-1 text-text">
          <input type="checkbox" checked={stop} onChange={(e) => setStop(e.target.checked)} className="size-4 accent-accent" />
          {t('terminals.many.alsoStop')}</label>
      )}
    </AlertDialog>
  )
}
