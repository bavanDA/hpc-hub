import { MoreVertical } from 'lucide-react'
import { useRef, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { AlertDialog } from '../ui/AlertDialog'
import { IconButton } from '../ui/IconButton'
import { useToast } from '../useToast'
import { MenuItem } from './MenuItem'
import { Popover } from './Popover'
import { RenameDialog } from './RenameDialog'
import { sayStopped } from './stopped'
import { tabKey } from './tabKey'
import { close, update } from './tabs'
import { getTab } from './tabStore'
import { canMoveOut, moveOut } from './window/tabWindow'

/** What the menu acts on: a listed session, or an open tab's. */
export type Target = { cluster: string; name: string; kind: 'tmux' | 'screen'; node: string; title: string }

export type Renamed = { note: string }  // why the agent's own chat kept its name, when it did

export const inputClass = 'h-10 w-full rounded-lg border border-line-strong bg-window px-3 outline-none '
  + 'focus:border-accent focus:ring-1 focus:ring-accent'

/** remote: the agent's own page for this chat (claude.ai), or the code that pairs the ChatGPT app. */
export function SessionMenu({ target, onChanged, remote }: { target: Target; onChanged: () => void
  remote?: { label: string; act: () => void } }) {
  const toast = useToast()
  const [at, setAt] = useState<{ x: number; y: number } | null>(null)
  const button = useRef<HTMLSpanElement>(null)
  const [dialog, setDialog] = useState<'rename' | 'stop' | null>(null)
  const params = { cluster: target.cluster, session: target.name, node: target.node }
  const key = tabKey(target.cluster, target.name)
  const open = getTab(key)

  const run = (method: string, extra: Record<string, unknown>, after: (got: unknown) => void = () => {}) => {
    call(method, { ...params, ...extra })
      .then(after)
      .catch((e: Error) => toast(t('terminals.menu.failed', { error: e.message })))
      .finally(onChanged)
  }

  return (
    // Clicks in the menu and its dialogs are not clicks on the row it sits in
    <span className="contents" onClick={(e) => e.stopPropagation()}>
      <span ref={button}>
        <IconButton icon={MoreVertical} label={t('terminals.menu.session')} size={16} tip={!at} onClick={() => {
          const r = button.current!.getBoundingClientRect()
          setAt({ x: r.left, y: r.bottom + 4 })
        }} />
      </span>
      {at && (
        <Popover x={at.x} y={at.y} onClose={() => setAt(null)} opener={button}>
          {open && canMoveOut(open) && (
            <MenuItem onClick={() => { setAt(null); void moveOut(open) }}>{t('terminals.window.open')}</MenuItem>
          )}
          {remote && <MenuItem onClick={() => { setAt(null); remote.act() }}>{remote.label}</MenuItem>}
          <MenuItem onClick={() => { setAt(null); setDialog('rename') }}>{t('terminals.menu.rename')}</MenuItem>
          <MenuItem danger onClick={() => { setAt(null); setDialog('stop') }}>{t('terminals.menu.stop')}</MenuItem>
        </Popover>
      )}
      {dialog === 'rename' && (
        <RenameDialog target={target} onClose={() => setDialog(null)}
          onRename={(label, chat) => run('terminals.rename', { label, kind: target.kind, chat },
            (got) => {
              update(key, { title: label })
              const { note } = got as Renamed
              if (note) toast(note, { stay: true })
            })} />
      )}
      {dialog === 'stop' && (
        <AlertDialog title={t('terminals.menu.stopTitle', { title: target.title })} keep={t('terminals.menu.keep')} act={t('terminals.menu.stopAct')}
          onClose={() => setDialog(null)} onAct={() => {
            setDialog(null)
            if (getTab(key)) close(key)
            run('terminals.stop', { kind: target.kind }, (got) => sayStopped(toast, got))
          }}>
          <p>{t('terminals.menu.stopsAll')}</p>
        </AlertDialog>
      )}
    </span>
  )
}
