import { X } from 'lucide-react'
import { useCallback, useState, type MouseEvent, type ReactNode } from 'react'

import { t, tn, tx } from '../../../i18n'
import { call } from '../../../rpc'
import type { Clip, Entry } from '../../../types/files'
import { useActiveCluster } from '../../clusters/active'
import { shortName } from '../../clusters/loginCopy'
import { AlertDialog } from '../../ui/AlertDialog'
import { ConfirmDialog } from '../../files/ConfirmDialog'
import { ContextMenu } from '../../files/ContextMenu'
import { basename, isArchive, isDir, parent } from '../../files/format'
import { pickFiles, useLocalFiles } from '../../files/local'
import { NameDialog } from '../../files/NameDialog'
import type { How } from '../../files/PasteDialog'
import { copyInto, extractHere } from '../../files/taken'
import { usePaste } from '../../files/usePaste'
import { noted } from '../../report/recent'
import { copyText } from '../../terminals/xterm'
import { useToast } from '../../useToast'
import { movedFiles } from '../store'
import { manyMenu, treeMenu } from './treeNav'

const NAMED = 20  // how many of the files to delete are named; the rest are counted

type Item = { path: string; entry: Entry }
type Menu = { x: number; y: number; path: string; entry: Entry | null; many?: Item[] }

/** What the tree does to its files: the right-click menu and its dialogs, with the Files page's rename, new folder,
 *  delete, zip and Copy/Move then Paste. After a change only the folder it touched loads again. */
export function useTreeMenu({ cluster, root, load, expand, forget, upload, landed, open, onBrowse, onDownload,
  onRoot, afterMany }: {
  cluster: string; root: string
  load: (dir: string) => void                    // list it again
  expand: (dir: string) => void                  // unfold it in the tree
  forget: (path: string) => void                 // gone or renamed: fold it and what is under it
  upload: (paths: string[], dir: string) => void
  landed: (id: string, dir: string) => void      // a copy into dir started; dir loads again when it ends
  open: (path: string, entry: Entry) => void
  onBrowse?: (path: string) => void; onDownload?: (path: string) => void; onRoot: (path: string) => void
  afterMany?: () => void                         // several were acted on: the tree lets go of them
}) {
  const toast = useToast()
  const { clusters, sessions } = useActiveCluster()
  const here = shortName(clusters?.find((c) => c.id === cluster) ?? { name: cluster })
  const connected = !!sessions[cluster]?.connected
  const [menu, setMenu] = useState<Menu | null>(null)
  const { downloadAll } = useLocalFiles(cluster, here)
  const [dialog, setDialog] = useState<ReactNode>(null)
  const close = useCallback(() => setDialog(null), [])
  const failed = (e: Error) => toast(t('code.files.ops.failed', { error: e.message }))
  // where Paste goes: the folder right-clicked (a file: its folder), else the tree's folder
  const into = menu ? (menu.entry && !isDir(menu.entry) ? parent(menu.path) : menu.path) : root

  const start = (clips: Clip[], skip: string[], how: How, total: number) => {
    const dir = into
    return copyInto({ cluster, dir }, clips, { skip, how, total }, {
      started: (id, c) => { landed(id, dir); expand(dir); toast(t('code.treeMenu.copying', { name: c.name, dir: basename(dir) })) },
      failed: (e) => toast(t('code.files.ops.couldNotStart', { error: e.message })),
      none: toast,
    })
  }
  const moveInto = (paths: string[], folder: string) => {
    call<string[]>('files.move', { cluster, paths, folder })
      .then((why) => {
        toast(why.length ? t('code.files.ops.notMoved', { why: why.join('; ') })
          : t('code.files.ops.moved', { what: paths.map(basename).join(', '), dir: basename(folder) }))
        // open tabs follow what moved; a name the cluster says stayed put keeps its tab where it was
        paths.filter((p) => !why.some((w) => w.includes(basename(p))))
          .forEach((p) => movedFiles(cluster, p, `${folder.replace(/\/+$/, '')}/${basename(p)}`))
        paths.forEach(forget)
        new Set([folder, ...paths.map(parent)]).forEach(load)
        expand(folder)
      })
      .catch(failed)
  }
  const { held, drop, hold, paste } =
    usePaste({ cluster, here, path: into, connected, sessions, start, moveInto, setDialog, close })

  const newFolder = (dir: string) => setDialog(
    <NameDialog title={t('code.files.ops.newFolder')} action={t('code.files.ops.create')} onClose={close}
      onDone={(n) => call('files.mkdir', { cluster, path: dir, name: n })
        .then(() => { toast(t('code.files.ops.created', { name: n })); load(dir); expand(dir) }).catch(failed)} />)
  const newFile = (dir: string) => setDialog(
    <NameDialog title={t('code.treeMenu.newFile')} action={t('code.files.ops.create')} onClose={close}
      onDone={(n) => {
        const path = `${dir.replace(/\/+$/, '')}/${n}`
        call('code.new_file', { cluster, path })
          .then(() => {
            toast(t('code.files.ops.created', { name: n })); load(dir); expand(dir)
            open(path, { name: n, kind: 'f', size: 0, mtime: 0 })
          })
          .catch(failed)
      }} />)
  const uploadInto = (dir: string) => {
    pickFiles(t('code.files.ops.uploadTo', { cluster: here, dir }))
      .then((paths) => { if (paths.length) { upload(paths, dir); expand(dir) } })
      .catch(failed)
  }

  /** The menu on several picked items of one folder. */
  const actMany = (many: Item[]) => {
    const paths = many.map((m) => m.path)
    const dir = parent(paths[0])
    const n = many.length
    const then = () => { setMenu(null); afterMany?.() }
    return manyMenu(n, {
      download: () => { void downloadAll(paths); then() },
      zip: () => {
        then()
        setDialog(<NameDialog title={tn('code.treeMenu.zipTitle', n)} action={t('code.treeMenu.makeZip')}
          initial={basename(dir) || 'files'} onClose={close} onDone={(name) => {
            toast(tn('code.treeMenu.zippingMany', n, { cluster: here }))
            call<string>('files.zip_many', { cluster, paths, name })
              .then((made) => { toast(t('code.treeMenu.made', { name: made })); load(dir) })
              .catch(failed)
          }} />)
      },
      copy: () => {
        hold(many.map((m) => m.entry), false, dir)
        then()
        toast(tn('code.treeMenu.copiedMany', n))
      },
      move: () => {
        hold(many.map((m) => m.entry), true, dir)
        then()
        toast(tn('code.treeMenu.movingMany', n))
      },
      delete: () => { setMenu(null); remove(many) },
    })
  }

  const rename = (path: string) => setDialog(
    <NameDialog title={t('code.files.ops.renameTitle', { name: basename(path) })} action={t('common.rename')}
      initial={basename(path)} onClose={close}
      onDone={(n) => call('files.rename', { cluster, path, name: n })
        .then(() => {
          movedFiles(cluster, path, `${parent(path).replace(/\/+$/, '')}/${n}`)  // its open tab follows
          forget(path)
          toast(t('code.files.ops.renamed', { name: n }))
          load(parent(path))
        }).catch(failed)} />)

  /** Delete these, after asking; several are named, so one picked by mistake is seen. */
  const remove = (items: Item[]) => {
    const n = items.length
    const dir = parent(items[0].path)
    if (n === 1) {
      const [{ path, entry }] = items
      const name = basename(path)
      setDialog(<ConfirmDialog title={t('code.files.ops.deleteTitle', { name })} action={t('common.delete')} onClose={close}
        text={t(isDir(entry) ? 'code.files.ops.deleteFolderText' : 'code.files.ops.deleteText', { cluster: here })}
        onYes={() => call('files.delete', { cluster, path })
          .then(() => { forget(path); afterMany?.(); toast(t('code.files.ops.deleted', { name })); load(dir) }).catch(failed)} />)
      return
    }
    setDialog(<AlertDialog title={tn('code.files.ops.deleteMany', n)} keep={t('code.treeMenu.keepThem')}
      act={t('common.delete')} onClose={close} onAct={() => {
        close()
        afterMany?.()
        void (async () => {
          let gone = 0
          for (const { path } of items) {
            try { await call('files.delete', { cluster, path }); forget(path); gone++ } catch (e) { failed(e as Error) }
          }
          toast(tn('code.treeMenu.deletedOf', n, { gone }))
          load(dir)
        })()
      }}>
      <p>{t('code.treeMenu.deleteManyText', { cluster: here })}</p>
      <ul className="max-h-40 overflow-auto text-sm text-text">
        {items.slice(0, NAMED).map(({ path, entry }) => <li key={path} className="truncate" title={basename(path)}>
          {basename(path)}{isDir(entry) && '/'}</li>)}
        {n > NAMED && <li className="text-dim">{tn('code.treeMenu.andMore', n - NAMED)}</li>}
      </ul>
    </AlertDialog>)
  }

  const act = (path: string, entry: Entry | null) => {
    const name = basename(path)
    const dir = parent(path)
    const done = (msg: string) => () => { toast(msg); load(dir) }
    return treeMenu(path, entry, !!held && connected, {
      open: () => entry && open(path, entry),
      browse: () => onBrowse?.(path),
      root: () => onRoot(path),
      copyPath: () => void copyText(path).then((ok) => toast(ok ? t('code.files.ops.copiedPath', { path }) : t('common.couldNotCopy'))),
      download: () => onDownload?.(path),
      rename: () => rename(path),
      zip: () => {
        const unzip = !!entry && isArchive(entry)
        toast(unzip ? t('code.files.ops.extracting', { name }) : t('code.files.ops.zipping', { name, cluster: here }))
        if (unzip) {
          extractHere(cluster, path).then((went) => went && done(t('code.files.ops.extracted', { name }))()).catch(failed)
        } else {
          call<string>('files.zip', { cluster, path })
            .then((zip) => done(t('code.files.ops.zipped', { name, zip }))()).catch(failed)
        }
      },
      copy: () => entry && put(entry, path, false),
      move: () => entry && put(entry, path, true),
      delete: () => entry && remove([{ path, entry }]),
      newFolder: () => newFolder(path),
      newFile: () => newFile(path),
      upload: () => uploadInto(path),
      paste,
    })
  }
  /** Copy or Move: put it aside, as on the Files page, and its path on this computer's clipboard too. */
  const put = (entry: Entry, path: string, move: boolean) => {
    hold([entry], move, parent(path))
    navigator.clipboard?.writeText(path).catch(noted('Could not put the path on the clipboard'))
    toast(t(move ? 'code.treeMenu.movingHint' : 'code.treeMenu.copiedHint', { name: entry.name }))
  }

  /** Right-click on one of several picked rows. */
  const showMany = (ev: MouseEvent, many: Item[]) => {
    ev.preventDefault()
    ev.stopPropagation()
    setMenu({ x: ev.clientX, y: ev.clientY, path: many[0].path, entry: many[0].entry, many })
  }

  /** Right-click on a row (entry) or on empty space (entry null, path the tree's folder). */
  const show = (ev: MouseEvent, path: string, entry: Entry | null) => {
    ev.preventDefault()
    ev.stopPropagation()
    setMenu({ x: ev.clientX, y: ev.clientY, path, entry })
  }

  const heldLine = held && (
    <div className="flex shrink-0 items-center gap-1 border-t border-line px-2 py-1 text-xs text-dim">
      <span className="min-w-0 flex-1 truncate" title={held.items.map((c) => c.path).join('\n')}>
        {tx(held.move ? 'code.treeMenu.heldMoving' : 'code.treeMenu.heldCopied', { what: <b className="text-text">
          {held.items.length === 1 ? held.items[0].name : tn('code.files.items', held.items.length)}</b> })}
      </span>
      <button type="button" onClick={paste} disabled={!connected} title={t('code.treeMenu.pasteInto', { dir: basename(root) })}
        className="h-6 shrink-0 rounded-md px-1.5 font-semibold text-accent hover:bg-hover disabled:opacity-45">
        {held.move ? t('code.files.clip.moveHere') : t('code.files.clip.pasteHere')}</button>
      <button type="button" onClick={drop} aria-label={held.move ? t('code.files.clip.cancelMove') : t('code.files.clip.forgetCopy')}
        title={held.move ? t('code.files.clip.cancelMove') : t('code.files.clip.forgetCopy')}
        className="grid size-6 shrink-0 place-items-center rounded-md hover:bg-hover hover:text-text"><X size={14} />
      </button>
    </div>
  )

  const element = <>
    {menu && <ContextMenu x={menu.x} y={menu.y} onClose={() => setMenu(null)} sections={menu.many ? actMany(menu.many) : act(menu.path, menu.entry)} />}
    {dialog}
  </>
  return { show, showMany, remove, rename, newFolder, newFile, uploadInto, heldLine, element, moveInto, at: menu?.entry ? menu.path : null }
}
