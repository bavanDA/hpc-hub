import { ArrowRightLeft, CircleCheck, CircleX, Globe, Laptop, X } from 'lucide-react'

import { t } from '../../i18n'
import type { Transfer } from '../../types/files'
import { line } from './transferLine'

export function TransferRow({ t: x, onX, compact = false }: { t: Transfer; onX: () => void; compact?: boolean }) {
  const fraction = x.total ? Math.min(1, x.done / x.total) : 0
  const pct = x.total ? Math.round(fraction * 100) : 0
  const failed = x.finished && !!x.error
  // what it waits for, or why it failed, shows whole
  const fit = x.finished && !failed ? 'truncate' : '[overflow-wrap:anywhere]'
  const Icon = x.finished ? (failed ? CircleX : CircleCheck) : x.how === 'globus' ? Globe
    : x.how === 'laptop' ? Laptop : ArrowRightLeft
  const cancelling = !!x.cancelling
  const heading = compact ? (x.name || x.title) : x.title
  return (
    <div className={`flex items-center ${compact ? 'gap-2 px-2.5 py-2' : 'gap-3 px-4 py-2.5'}`}>
      <Icon size={compact ? 15 : 18} className={`shrink-0 ${failed ? 'text-bad' : 'text-dim'}`} />
      <div className="min-w-0 flex-1">
        <div className={`truncate ${compact ? 'text-xs font-medium' : 'text-base'}`} title={x.title}>{heading}</div>
        <div role="progressbar" aria-label={heading} aria-valuenow={x.finished ? 100 : pct}
          aria-valuemin={0} aria-valuemax={100}
          className="mt-1 h-1.5 overflow-hidden rounded-full bg-pill">
          <div className={`h-full rounded-full transition-[width] duration-300 ${
            failed ? 'bg-bad' : 'bg-accent'} ${
            !x.finished && !x.total ? 'w-1/3 animate-pulse' : ''}`}
            style={x.finished ? { width: '100%' } : x.total ? { width: `${fraction * 100}%` } : undefined} />
        </div>
        <div className={`mt-1 ${fit} tabular-nums text-dim ${compact ? 'text-xs' : 'text-sm'}`}>{line(x)}</div>
      </div>
      <button onClick={onX} disabled={cancelling} title={x.finished ? t('code.files.transfer.remove') : t('common.cancel')}
        aria-label={x.finished ? t('code.files.transfer.remove') : t('common.cancel')}
        className={`grid shrink-0 place-items-center rounded-md text-dim hover:bg-hover hover:text-text
          disabled:opacity-40 ${compact ? 'size-6' : 'size-8'}`}>
        <X size={compact ? 14 : 16} />
      </button>
    </div>
  )
}
