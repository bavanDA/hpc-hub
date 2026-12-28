// The bar over the open file, the desktop's: its path, Reload, Find, Ask and Save (with Follow for a log, Submit job
// for a Slurm script). Tapping the path shows what a right click and the menus do on a desktop. A file opens in view
// mode, so scrolling never brings up the keyboard: Edit, in Save's place, starts typing.
import { Clock, Eye, Pencil, Play, RefreshCw, Save, Search, Send } from 'lucide-react'

import { isDirty, type OpenFile } from '@shared/components/code/store'
import { useSubmitting } from '@shared/components/code/submitting'
import { Button } from '@shared/components/ui/Button'
import { IconButton } from '@shared/components/ui/IconButton'
import { t } from '@shared/i18n'
import { Menu, type MenuItem } from '../../ui'

// A Markdown file shows as its page (page): Edit shows the text to type in, and Page goes back to the page.
export function FileBar({ file, slurm, following, asking, badge, canEdit, menu, log, page = false, markdown = false,
  onReload, onFind, onAsk, onSave, onEdit, onSubmit, onFollow, onPage }: {
  file: OpenFile; slurm: boolean; following: boolean; asking: boolean; badge: number; canEdit: boolean
  menu: MenuItem[][]; log: boolean; page?: boolean; markdown?: boolean; onReload: () => void; onFind: () => void
  onAsk: () => void; onSave: () => void; onEdit: () => void; onSubmit: () => void; onFollow: () => void
  onPage?: () => void
}) {
  const dirty = isDirty(file)
  const submitting = useSubmitting(file)
  return (
    <div className="flex h-10 shrink-0 items-center gap-0.5 border-b border-line px-2">
      <Menu label={t('phone.code.fileBar.more', { path: file.path })} groups={menu}
        trigger={<span className="block truncate font-mono text-xs text-dim">{file.path}</span>}
        className="flex h-full min-w-0 flex-1 items-center text-left pr-1" />
      {slurm && file.writable && <Button size="sm" kind="ghost" disabled={submitting} onClick={onSubmit}>
        <Send size={14} />{submitting ? t('phone.code.fileBar.submitting') : t('phone.code.fileBar.submitJob')}</Button>}
      {log && (
        <Button size="sm" kind={following ? 'secondary' : 'ghost'} onClick={onFollow}>
          {following ? <Clock size={14} /> : <Play size={14} />}
          {following ? t('phone.code.fileBar.following') : t('phone.code.fileBar.follow')}</Button>
      )}
      <IconButton icon={RefreshCw} label={t('phone.code.fileBar.reload')} size={14} className="!size-8" onClick={onReload} />
      {!log && !page && <IconButton icon={Search} label={t('phone.code.fileBar.find')} size={14} className="!size-8"
        onClick={onFind} />}
      {markdown && !page && onPage && <IconButton icon={Eye} label={t('phone.code.fileBar.showAsPage')} size={14}
        className="!size-8" onClick={onPage} />}
      <button type="button" onClick={onAsk} aria-pressed={asking} aria-label={t('phone.code.fileBar.askAbout')}
        className={`relative flex h-8 items-center gap-1.5 rounded-md px-2.5 text-sm font-semibold
          ${asking ? 'bg-selected' : 'active:bg-pressed'}`}>
        {t('phone.code.ask')}{badge > 0 && <span className="grid min-w-4 place-items-center rounded-full bg-accent px-1 text-[11px]
          text-white">{badge}</span>}
      </button>
      {!canEdit || (file.editing && !page)
        ? <Button size="sm" kind={dirty ? 'primary' : 'ghost'} disabled={!dirty || !file.writable} onClick={onSave}>
            <Save size={14} /> {t('common.save')}</Button>
        : <Button size="sm" kind="ghost" onClick={onEdit}><Pencil size={14} /> {t('common.edit')}</Button>}
    </div>
  )
}
