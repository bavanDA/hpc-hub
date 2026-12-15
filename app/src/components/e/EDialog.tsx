import { ArrowLeft, Minus, X, type LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

import { t } from '../../i18n'
import { useEscape } from '../ui/useEscape'
import { OnTop } from '../ui/OnTop'

/** onMinimize: a – beside the close button, as on a window (the report shrinks to a bar with it). footer: a bar of its
 *  own along the bottom, under a line, drawn as given (Settings' Disconnect all and quit). above: over every other
 *  window, a question (Confirm) too. */
export function EDialog({ title, icon: Icon, onClose, onBack, onMinimize, children, actions, footer, width = 520,
  above = false }: {
  title: string; icon?: LucideIcon; onClose: () => void; onBack?: () => void; onMinimize?: () => void
  children: ReactNode; actions?: ReactNode; footer?: ReactNode
  width?: number; above?: boolean
}) {
  useEscape(onClose)
  return (
    <OnTop>
      <div className={`style-e dialog-scrim fixed inset-0 ${above ? 'z-[60]' : 'z-40'} grid place-items-center bg-scrim p-4`}
        onMouseDown={onClose}>
        <div role="dialog" aria-modal="true" aria-label={title} onMouseDown={(e) => e.stopPropagation()}
          style={{ maxWidth: width }} className="dialog-in flex max-h-[90vh] w-full flex-col rounded-xl bg-window
            shadow-[var(--shadow-dialog)]">
          <header className={`flex h-14 shrink-0 items-center gap-2 pr-2 ${onBack ? 'pl-2' : 'pl-5'}`}>
            {onBack && <button type="button" aria-label={t('common.back')} onClick={onBack} className="grid size-9
              place-items-center rounded-md text-dim hover:bg-hover active:bg-pressed"><ArrowLeft size={18} /></button>}
            {Icon && <Icon size={20} className="shrink-0" />}
            <h2 className="min-w-0 flex-1 text-lg font-semibold [overflow-wrap:anywhere]">{title}</h2>
            {onMinimize && <button type="button" aria-label={t('app.e.minimize')} title={t('app.e.minimize')}
              onClick={onMinimize}
              className="grid size-9 place-items-center rounded-md text-dim hover:bg-hover active:bg-pressed">
              <Minus size={18} /></button>}
            <button type="button" aria-label={t('common.close')} onClick={onClose} className="grid size-9 place-items-center
              rounded-md text-dim hover:bg-hover active:bg-pressed"><X size={18} /></button>
          </header>
          <div className="min-h-0 flex-1 overflow-y-auto pb-2">{children}</div>
          {actions && <footer className="flex shrink-0 gap-2 px-5 pt-3 pb-5 [&>button]:h-11">{actions}</footer>}
          {footer && <footer className="shrink-0 border-t border-line">{footer}</footer>}
        </div>
      </div>
    </OnTop>
  )
}
