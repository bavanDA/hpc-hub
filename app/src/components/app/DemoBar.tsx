// The website's demo (hpchub.staylazy.app/demo/) says what it is on every screen: some screens have password and key
// boxes, and a visitor should know nothing typed there leaves the page (owner, 2026-12-15).
import { t } from '../../i18n'

export function DemoBar() {
  return (
    <div role="note" className="fixed inset-x-0 top-0 z-[90] flex h-7 items-center justify-center bg-accent px-3
      text-xs font-medium text-on-accent">
      {t('app.demoBar')}
    </div>
  )
}
