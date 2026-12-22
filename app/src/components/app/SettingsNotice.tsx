// A damaged settings file (hpc_hub/core/settings_file.py): what happened and where the damaged file is kept, at the
// bottom of the window until you close it. Over every screen, the first start's too, and on the phone.
import { CircleAlert } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { useEvent } from '../../hooks'
import { t } from '../../i18n'
import { call } from '../../rpc'
import { noted } from '../report/recent'
import { Button } from '../ui/Button'

export function NoticeCard({ lines, onClose }: { lines: string[]; onClose: () => void }) {
  if (!lines.length) return null
  return (
    <div role="alert" className="fixed inset-x-0 bottom-0 z-[90] flex flex-wrap items-start gap-3 border-t
      border-line-strong bg-window px-4 py-3 shadow-md">
      <CircleAlert size={18} className="mt-0.5 shrink-0 text-bad" />
      <div className="min-w-0 flex-1 basis-[14rem] text-base">
        {lines.map((line) => <p key={line} className="select-text [overflow-wrap:anywhere]">{line}</p>)}
      </div>
      <Button onClick={onClose}>{t('common.ok')}</Button>
    </div>
  )
}

export function SettingsNotice() {
  const [lines, setLines] = useState<string[]>([])
  const ask = useCallback(() => {
    call<string[]>('setup.notices').then(setLines).catch(noted('Could not ask about damaged settings files'))
  }, [])
  useEffect(ask, [ask])
  useEvent('settings-notice', ask)
  const close = () => {
    setLines([])
    call('setup.notices_seen').catch(noted('Could not close the note about damaged settings files'))
  }
  return <NoticeCard lines={lines} onClose={close} />
}
