import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { inTauri } from '../components/app/platform'
import { ScratchBanner } from '../components/backup/ScratchBanner'
import { setActiveCluster, useActiveCluster } from '../components/clusters/active'
import { shortName } from '../components/clusters/loginCopy'
import { ActionBar, type Action } from '../components/files/ActionBar'
import { ClipBanner } from '../components/files/ClipBanner'
import { ConfirmDialog } from '../components/files/ConfirmDialog'
import { ContextMenu } from '../components/files/ContextMenu'
import { DropCover } from '../components/files/DropCover'
import { FolderView } from '../components/files/FolderView'
import { EDIT_LIMIT, isDir, isText, join, kind, parent, sorted } from '../components/files/format'
import { ImageDialog } from '../components/files/ImageDialog'
import { keyAction } from '../components/files/keys'
import { memory } from '../components/files/memory'
import { menuFor } from '../components/files/menu'
import { NameDialog } from '../components/files/NameDialog'
import { extractHere } from '../components/files/taken'
import { PathBar } from '../components/files/PathBar'
import { Preview } from '../components/files/Preview'
import { Transfers } from '../components/files/Transfers'
import { useCopies } from '../components/files/useCopies'
import { useListing } from '../components/files/useListing'
import { usePaste } from '../components/files/usePaste'
import { PdfDialog } from '../components/pdf/PdfDialog'
import { MdDialog } from '../components/files/MdDialog'
import { isMarkdown } from '../components/markdown/viewMode'
import { noted } from '../components/report/recent'
import { noSlurm } from '../components/clusters/server'
import { useTools } from '../components/tools/useTools'
import { Spinner } from '../components/ui/Spinner'
import { useToast } from '../components/useToast'
import { t, tn } from '../i18n'
import { useGo, usePageParams } from '../nav'
import { call } from '../rpc'
import type { Entry, Sort } from '../types/files'

export function Files() {
  const toast = useToast()
  const goPage = useGo()
  const params = usePageParams()  // opened from elsewhere: an Open menu, Ask all's answers
  useLayoutEffect(() => {  // opened for a cluster and folder: go there
    if (params.cluster && params.path) memory.paths[params.cluster] = params.path
    if (params.cluster) setActiveCluster(params.cluster)
  }, [params.cluster, params.path])
  const { clusters, sessions, cluster: active, error: clustersError } = useActiveCluster()
  const cluster = memory.cluster = active?.id ?? ''
  const [sort, setSortState] = useState<Sort>(memory.sort)
  const [preview, setPreview] = useState(memory.preview)
  const [dialog, setDialog] = useState<ReactNode>(null)
  const [menu, setMenu] = useState<{ x: number; y: number; entry: Entry | null } | null>(null)
  const tools = useTools()

  const setSort = (s: Sort) => { memory.sort = s; setSortState(s) }
  const close = useCallback(() => setDialog(null), [])

  const here = active ? shortName(active) : cluster
  const connected = !!sessions[cluster]?.connected
  const { listing, path, loading, error, places, selected, picked, pickRows, go } =
    useListing(cluster, connected, clusters)
  // sorted once per listing or sort, not on every draw (a click in a big folder draws the page a few times)
  const entries = useMemo(() => listing ? sorted(listing.entries, sort) : [], [listing, sort])
  const chosen = entries.filter((e) => picked.has(e.name))
  const entry = chosen.length === 1 ? chosen[0] : null  // the one a preview, rename or open works on

  const refresh = () => go(path)
  const done = (msg: string) => () => { toast(msg); refresh() }
  const failed = (e: Error) => toast(t('code.files.ops.failed', { error: e.message }))

  const { local, upload, uploadPaths, download, transfers, start } =
    useCopies({ cluster, here, path, connected, refresh })
  const moveInto = (paths: string[], folder: string) => {
    const what = paths.length === 1 ? paths[0].split('/').pop() ?? '' : tn('code.files.items', paths.length)
    call<string[]>('files.move', { cluster, paths, folder })
      .then((why) => {
        toast(why.length ? t('code.files.ops.notMoved', { why: why.join('; ') })
          : t('code.files.ops.moved', { what, dir: folder.split('/').pop() || folder }))
        refresh()
      })
      .catch(failed)
  }
  const { held, drop, hold, paste } =
    usePaste({ cluster, here, path, connected, sessions, start, moveInto, setDialog, close })

  /** Paste: files copied on this computer upload here; otherwise what Copy or Move put aside comes here. */
  const pasteAny = async () => {
    if (!connected || !path) { toast(t('code.files.ops.openFolderFirst')); return }
    let found: string[] = []
    try {
      found = inTauri ? await call<string[]>('files.copied_here') : []
    } catch (e) {
      if (!held) { toast((e as Error).message); return }
    }
    if (found.length) uploadPaths(found)
    else if (held) paste()
    else toast(t('code.files.page.nothingToPaste'))
  }
  const pasteRef = useRef(pasteAny)
  pasteRef.current = pasteAny

  useEffect(() => {  // Ctrl+V (⌘V) anywhere on the page but in a text box
    const onKey = (ev: KeyboardEvent) => {
      if (!(ev.ctrlKey || ev.metaKey) || ev.key.toLowerCase() !== 'v' || ev.shiftKey || ev.altKey) return
      const el = ev.target as HTMLElement | null
      if (el?.closest('input, textarea, [contenteditable="true"], [role="dialog"]')) return
      ev.preventDefault()
      void pasteRef.current()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])

  // files dragged here from this computer upload into the open folder
  const [dropping, setDropping] = useState(false)
  const dropTo = useRef({ ok: false, upload: uploadPaths })
  dropTo.current = { ok: connected && !!path, upload: uploadPaths }
  useEffect(() => {
    if (!inTauri) return
    let off: (() => void) | undefined
    let gone = false
    import('@tauri-apps/api/webview').then(({ getCurrentWebview }) => getCurrentWebview().onDragDropEvent((ev) => {
      const p = ev.payload
      if (p.type === 'enter') setDropping(dropTo.current.ok && p.paths.length > 0)  // rows dragged here carry none
      else if (p.type === 'leave') setDropping(false)
      else if (p.type === 'drop') {
        setDropping(false)
        if (dropTo.current.ok && p.paths.length) dropTo.current.upload(p.paths)
      }
    })).then((f) => { if (gone) f(); else off = f }).catch(noted('Could not listen for files dropped on the page'))
    return () => { gone = true; off?.() }
  }, [])

  const open = (e: Entry) => {
    const p = join(path, e.name)
    if (isDir(e)) go(p)
    else if (kind(e) === 'image') setDialog(<ImageDialog cluster={cluster} path={p} onClose={close} />)
    else if (kind(e) === 'pdf') {
      setDialog(<PdfDialog cluster={cluster} path={p} subtitle={t('code.files.where', { cluster: here, path: p })} onClose={close} />)
    }
    else if (isText(e) && isMarkdown(e.name)) {
      setDialog(<MdDialog cluster={cluster} path={p} subtitle={t('code.files.where', { cluster: here, path: p })} onClose={close}
        onEdit={() => { close(); edit(e) }} onDownload={() => local.download(p)}
        onOpenFile={(f, line) => { close(); openInCode(f, line) }} />)
    }
    else if (isText(e) && e.size < EDIT_LIMIT) edit(e)
    else local.download(p, true)  // no preview here: download and open it
  }
  // a Markdown file opens as text beside its page (Split)
  const edit = (e: Entry) => goPage('code', { cluster, path: join(path, e.name), ...(isMarkdown(e.name) ? { md: 'split' } : {}) })
  const openInCode = (p: string, line?: number) => goPage('code', { cluster, path: p, ...(line ? { line: String(line) } : {}) })
  const rename = (e: Entry) => setDialog(
    <NameDialog title={t('code.files.ops.renameTitle', { name: e.name })} action={t('common.rename')} initial={e.name}
      onClose={close} onDone={(n) => call('files.rename', { cluster, path: join(path, e.name), name: n })
        .then(done(t('code.files.ops.renamed', { name: n }))).catch(failed)} />)
  const newFolder = () => {
    if (!connected || !path) return
    setDialog(<NameDialog title={t('code.files.ops.newFolder')} action={t('code.files.ops.create')} onClose={close}
      onDone={(n) => call('files.mkdir', { cluster, path, name: n }).then(done(t('code.files.ops.created', { name: n })))
        .catch(failed)} />)
  }
  const remove = (e: Entry) => setDialog(
    <ConfirmDialog title={t('code.files.ops.deleteTitle', { name: e.name })} action={t('common.delete')} onClose={close}
      text={t(isDir(e) ? 'code.files.ops.deleteFolderText' : 'code.files.ops.deleteText', { cluster: here })}
      onYes={() => call('files.delete', { cluster, path: join(path, e.name) })
        .then(done(t('code.files.ops.deleted', { name: e.name }))).catch(failed)} />)
  const zip = (e: Entry) => {
    const p = join(path, e.name)
    if (kind(e) === 'archive') {
      toast(t('code.files.ops.extracting', { name: e.name }))
      extractHere(cluster, p).then((went) => went && done(t('code.files.ops.extracted', { name: e.name }))()).catch(failed)
    } else {
      toast(t('code.files.ops.zipping', { name: e.name, cluster: here }))
      call<string>('files.zip', { cluster, path: p })
        .then((zip) => done(t('code.files.ops.zipped', { name: e.name, zip }))()).catch(failed)
    }
  }
  const copyPath = (e: Entry | null) => {
    const p = e ? join(path, e.name) : path
    navigator.clipboard.writeText(p).then(() => toast(t('code.files.ops.copiedPath', { path: p })))
      .catch(() => toast(t('common.couldNotCopy')))
  }
  /** Copy or Move puts the picked rows aside. Their paths go on this computer's clipboard too, so a Paste after it
   * pastes these, not files copied earlier on this computer. */
  const holdPicked = (es: Entry[], move: boolean) => {
    if (!es.length) return
    hold(es, move)
    navigator.clipboard?.writeText(es.map((e) => join(path, e.name)).join('\n'))
      .catch(noted('Could not put the paths on the clipboard'))
    toast(t(move ? 'code.files.page.moving' : 'code.files.page.copied',
      { what: es.length === 1 ? es[0].name : tn('code.files.items', es.length) }))
  }
  const removeAll = (es: Entry[]) => {
    if (es.length === 1) { remove(es[0]); return }
    setDialog(<ConfirmDialog title={tn('code.files.ops.deleteMany', es.length)} action={t('common.delete')} onClose={close}
      text={t('code.files.page.deleteManyText', { cluster: here, names: es.map((e) => e.name).join(', ') })}
      onYes={async () => {
        const bad: string[] = []
        for (const e of es) {
          await call('files.delete', { cluster, path: join(path, e.name) }).catch(() => bad.push(e.name))
        }
        toast(bad.length ? t('code.files.page.couldNotDelete', { names: bad.join(', ') })
          : tn('code.files.page.deletedMany', es.length))
        refresh()
      }} />)
  }
  const folderOf = (e: Entry | null) => (e && isDir(e) ? join(path, e.name) : path)

  /** An action on the picked rows; open, rename and zip take one. */
  const act = (a: Action, es: Entry[] = chosen) => {
    if (!es.length) return
    if (a === 'download') download(es)
    else if (a === 'delete') removeAll(es)
    else if (a === 'copy' || a === 'move') holdPicked(es, a === 'move')
    else if (es.length === 1) ({ open, rename, zip } as Record<string, (e: Entry) => void>)[a](es[0])
  }
  const key = (k: string, e: Entry | null) => {
    if (k === 'Backspace') { go(parent(path)); return true }
    if (k === 'Ctrl+C' || k === 'Ctrl+X') { act(k === 'Ctrl+C' ? 'copy' : 'move'); return chosen.length > 0 }
    const a = keyAction(k)
    if (!a || !chosen.length) return false
    act(a, a === 'open' && e ? [e] : chosen)
    return true
  }
  const onMenu = menu?.entry ? (chosen.some((e) => e.name === menu.entry!.name) ? chosen : [menu.entry]) : []
  const items = menu && menuFor(menu.entry, true, {
    open: () => act('open', onMenu), edit: () => menu.entry && edit(menu.entry),
    copyPath: () => copyPath(menu.entry), download: () => act('download', onMenu),
    rename: () => act('rename', onMenu), zip: () => act('zip', onMenu), copy: () => act('copy', onMenu),
    move: () => act('move', onMenu), delete: () => act('delete', onMenu),
    newFolder, upload, paste: () => void pasteAny(),
    // a server without Slurm has no VS Code (it runs as a Slurm job): Code opens its files
    vscode: noSlurm(active, sessions[cluster]) ? undefined : () => tools.open(cluster, here, 'vscode', folderOf(menu.entry)),
    claude: () => tools.open(cluster, here, 'agent:claude', folderOf(menu.entry)),
    code: () => goPage('code', { cluster, folder: folderOf(menu.entry) }),
  }, onMenu.length)

  if (clustersError && !clusters) return <p className="p-8 text-bad">{t('code.files.page.couldNotLoad', { error: clustersError })}</p>
  if (!clusters || !active) return <div className="grid h-full place-items-center"><Spinner size={24} /></div>

  return (
    <div className="flex h-full flex-col bg-window">
      {connected && <PathBar path={path}
        connected={connected} loading={loading} places={places} count={listing ? entries.length : null}
        preview={preview} onPreview={() => { memory.preview = !preview; setPreview(!preview) }}
        onGo={go} onUp={() => path && go(parent(path))} onRefresh={refresh} onNewFolder={newFolder}
        onUpload={upload} />}
      {connected && <ScratchBanner cluster={cluster} path={path} places={places}
        onOpen={() => goPage('backup', { cluster, step: 'plan' })} />}
      {held && <ClipBanner held={held} canPaste={connected && !!path} onPaste={paste} onDrop={drop} />}
      <div className="flex min-h-0 flex-1">
        <div className="relative flex min-w-0 flex-1 flex-col">
          <FolderView cluster={active} session={sessions[cluster]} listing={listing} error={error} entries={entries}
            sort={sort} onSort={setSort} selected={selected} picked={picked} onPick={pickRows} onOpen={open}
            onMenu={(e, x, y) => setMenu({ x, y, entry: e })} onKey={key}
            onMoveInto={(names, folder) => moveInto(names.map((n) => join(path, n)), join(path, folder.name))} />
          {dropping && <DropCover where={t('code.files.where', { cluster: here, path })} />}
        </div>
        {connected && preview && entry && !isDir(entry) && (
          <Preview cluster={cluster} dir={path} entry={entry} onOpen={() => open(entry)} onEdit={() => edit(entry)}
            onOpenFile={openInCode} />
        )}
      </div>
      {connected && <ActionBar picked={chosen} onAction={(a) => act(a)} />}
      <Transfers items={transfers.items.filter((x) => !x.finished)} onX={transfers.x} />
      {items && <ContextMenu x={menu.x} y={menu.y} sections={items} onClose={() => setMenu(null)} />}
      {dialog}
      {tools.dialog}
    </div>
  )
}
