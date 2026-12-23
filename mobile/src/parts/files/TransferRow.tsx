// A copy that is running or just done, as on the desktop: what, how far, and X (which asks first while it runs).
import { CircleCheck, CircleX, Globe, Smartphone, ArrowRightLeft, X } from 'lucide-react'
import { useState } from 'react'

import { useClusters } from '@shared/components/clusters/store'
import { line } from '@shared/components/files/transferLine'
import { t } from '@shared/i18n'
import type { Transfer } from '@shared/types/files'
import { ConfirmDialog } from '../../ui'
import { withShortNames } from '../code/util'

export function TransferRow({ t: copy, onX, flush = false }: { t: Transfer; onX: (t: Transfer) => void; flush?: boolean }) {
  const { clusters } = useClusters()
  const fraction = copy.total ? Math.min(1, copy.done / copy.total) : 0
  const failed = copy.finished && !!copy.error
  // what it waits for, or why it failed, shows whole
  const fit = copy.finished && !failed ? 'truncate' : '[overflow-wrap:anywhere]'
  const Icon = copy.finished ? (failed ? CircleX : CircleCheck) : copy.how === 'globus' ? Globe
    : copy.how === 'laptop' ? Smartphone : ArrowRightLeft
  const cancelling = !!copy.cancelling
  return (
    <div className={`flex items-center gap-3 py-2.5 ${flush ? '' : 'pr-1 pl-4'}`}>
      <Icon size={18} className={`shrink-0 ${failed ? 'text-bad' : 'text-dim'}`} />
      <div className="min-w-0 flex-1">
        <div className="truncate">{withShortNames(copy.title, clusters)}</div>
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-pill">
          <div className={`h-full rounded-full transition-[width] duration-300 ${failed ? 'bg-bad' : 'bg-text'} ${
            !copy.finished && !copy.total ? 'w-1/3 animate-pulse' : ''}`}
            style={copy.finished ? { width: '100%' } : copy.total ? { width: `${fraction * 100}%` } : undefined} />
        </div>
        <div className={`mt-1 ${fit} text-sm text-dim`}>{line(copy)}</div>
      </div>
      <button type="button" onClick={() => onX(copy)} disabled={cancelling}
        aria-label={copy.finished ? t('phone.files.transfer.remove') : t('common.cancel')}
        className="grid size-9 shrink-0 place-items-center rounded-md text-dim active:bg-pressed disabled:opacity-40">
        <X size={16} />
      </button>
    </div>
  )
}

/** X on a running copy asks first; on a finished one it just clears the row. */
export function useStopCopy(x: (t: Transfer) => void) {
  const [stop, setStop] = useState<Transfer | null>(null)
  const ask = (copy: Transfer) => (copy.finished || copy.error ? x(copy) : setStop(copy))
  const dialog = stop && <ConfirmDialog danger keep={t('phone.files.transfer.keep')} confirm={t('phone.files.transfer.stop')}
    title={t('phone.files.transfer.stopTitle', { name: stop.title.split(':')[0] })}
    text={t('phone.files.transfer.stopText')} onClose={() => setStop(null)} onConfirm={() => x(stop)} />
  return [ask, dialog] as const
}
