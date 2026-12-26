// What ⋮ offers for a session, on its row and on its tab: the desktop's Rename and Stop, the same calls and words, in
// windows that close with Android's Back. Returns the menu's items and the window to render.
import { useState, type ReactNode } from 'react'

import { RenameDialog } from '@shared/components/terminals/RenameDialog'
import type { Renamed, Stopped } from '@shared/components/terminals/SessionMenu'
import { tabKey } from '@shared/components/terminals/tabKey'
import { getTab } from '@shared/components/terminals/tabStore'
import { close, update } from '@shared/components/terminals/tabs'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import { BackLayer, ConfirmDialog, useToast, type MenuItem } from '../../ui'

export type Target = { cluster: string; name: string; kind: 'tmux' | 'screen'; node: string; title: string }

export function useSessionMenu(target: Target, onChanged: () => void): { items: MenuItem[]; dialog: ReactNode } {
  const toast = useToast()
  const [open, setOpen] = useState<'rename' | 'stop' | null>(null)
  const params = { cluster: target.cluster, session: target.name, node: target.node }
  const key = tabKey(target.cluster, target.name)
  const shut = () => setOpen(null)

  const run = (method: string, extra: Record<string, unknown>, after: (got: unknown) => void = () => {}) => {
    call(method, { ...params, ...extra })
      .then(after)
      .catch((e: Error) => toast(t('phone.sessions.menu.failed', { error: e.message })))
      .finally(onChanged)
  }

  const items: MenuItem[] = [
    { label: t('phone.sessions.menu.rename'), onClick: () => setOpen('rename') },
    { label: t('phone.sessions.menu.stop'), danger: true, onClick: () => setOpen('stop') },
  ]
  const dialog = open === 'rename'
    ? <BackLayer onBack={shut}><RenameDialog target={target} onClose={shut}
        onRename={(label, chat) => run('terminals.rename', { label, kind: target.kind, chat }, (got) => {
          update(key, { title: label })
          const { note } = got as Renamed
          if (note) toast(note, { stay: true })
        })} /></BackLayer>
    : open === 'stop'
      ? <ConfirmDialog title={t('phone.sessions.menu.stopTitle', { title: target.title })}
          keep={t('phone.sessions.menu.keepRunning')} confirm={t('phone.sessions.menu.stopSession')} danger
          text={t('phone.sessions.menu.stopsText')} onClose={shut}
          onConfirm={() => {
            if (getTab(key)) close(key)
            run('terminals.stop', { kind: target.kind }, (got) => {
              const note = (got as Stopped)?.note
              if (note) toast(note)
            })
          }} />
      : null
  return { items, dialog }
}
