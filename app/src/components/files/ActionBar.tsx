import { Copy, Download, FileArchive, FolderInput, FolderOpen, Package, Pencil, Trash2 } from 'lucide-react'

import { t, tn } from '../../i18n'
import type { Entry } from '../../types/files'
import { FlatButton } from './FlatButton'
import { isArchive } from './format'

export type Action = 'open' | 'download' | 'rename' | 'zip' | 'delete' | 'copy' | 'move'

/** The line at the bottom: how many items there are, or what to do with the picked ones; open, rename and zip take one. */
export function ActionBar({ picked, count, onAction }: { picked: Entry[]; count: number | null; onAction: (a: Action) => void }) {
  const none = picked.length === 0
  const one = picked.length === 1 ? picked[0] : null
  const archive = one !== null && isArchive(one)
  if (none) return (
    <div className="flex h-10 shrink-0 items-center border-t border-line bg-window px-3 text-sm text-dim">
      {count === null ? '' : tn('code.files.items', count)}</div>)
  return (
    <div className="flex h-10 shrink-0 items-center gap-0.5 border-t border-line bg-window px-1.5">
      <FlatButton icon={FolderOpen} label={t('common.open')} disabled={!one} onClick={() => onAction('open')} />
      <FlatButton icon={Download} label={t('code.files.actions.download')} disabled={false} onClick={() => onAction('download')} />
      <FlatButton icon={Pencil} label={t('common.rename')} disabled={!one} onClick={() => onAction('rename')} />
      <FlatButton icon={archive ? Package : FileArchive}
        label={archive ? t('code.files.actions.extract') : t('code.files.actions.zip')}
        disabled={!one} onClick={() => onAction('zip')} />
      <FlatButton icon={Trash2} label={t('common.delete')} disabled={false} danger onClick={() => onAction('delete')} />
      <span className="min-w-0 flex-1 truncate px-2 text-sm text-dim">
        {one ? one.name : tn('code.files.actions.selected', picked.length)}</span>
      <Pill icon={FolderInput} label={t('code.files.actions.move')} title={t('code.files.actions.moveTitle')}
        onClick={() => onAction('move')} />
      <Pill icon={Copy} label={t('common.copy')} title={t('code.files.actions.copyTitle')}
        onClick={() => onAction('copy')} />
    </div>
  )
}

function Pill({ icon: Icon, label, ...props }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { icon: typeof Copy; label: string }) {
  return (
    <button {...props}
      className="flex h-7 items-center gap-1.5 rounded-md border border-line-strong px-2.5 text-sm font-semibold
        hover:bg-hover active:bg-pressed disabled:pointer-events-none disabled:opacity-35">
      <Icon size={16} className="text-dim" /> {label}
    </button>
  )
}
