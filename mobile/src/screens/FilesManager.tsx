// Files, Browse: the desktop page on a phone (app/src/pages/Files.tsx): the path bar, the table, the action bar and
// running copies under it. A long press is the desktop's right-click menu. Uploads and downloads go through Android
// (parts/files/local.ts) and a file opens in a window instead of the preview pane.
import { useLayoutEffect, useState, type ReactNode } from 'react'
import { FolderOpen, FolderX } from 'lucide-react'

import { setActiveCluster, useActiveCluster } from '@shared/components/clusters/active'
import { ClusterPicker } from '@shared/components/clusters/ClusterPicker'
import { shortName } from '@shared/components/clusters/loginCopy'
import { NotConnected } from '@shared/components/clusters/NotConnected'
import { ActionBar, type Action } from '@shared/components/files/ActionBar'
import { ClipBanner } from '@shared/components/files/ClipBanner'
import { ConfirmDialog } from '@shared/components/files/ConfirmDialog'
import { basename, isDir, isText, join, kind, parent, sorted } from '@shared/components/files/format'
import { memory } from '@shared/components/files/memory'
import { menuFor } from '@shared/components/files/menu'
import { NameDialog } from '@shared/components/files/NameDialog'
import { PathBar } from '@shared/components/files/PathBar'
import { copyInto, extractHere } from '@shared/components/files/taken'
import { useListing } from '@shared/components/files/useListing'
import { useTransfers } from '@shared/components/files/useTransfers'
import { isMarkdown } from '@shared/components/markdown/viewMode'
import { copyText } from '@shared/components/terminals/xterm'
import { EmptyState } from '@shared/components/ui/EmptyState'
import { Spinner } from '@shared/components/ui/Spinner'
import { t } from '@shared/i18n'
import { useGo, usePageParams } from '@shared/nav'
import { call } from '@shared/rpc'
import type { Entry, Sort } from '@shared/types/files'
import { ScratchBanner } from '../parts/backup/ScratchBanner'
import { setClip, useClip } from '../parts/files/clip'
import { FileList, useFolderPress } from '../parts/files/FileList'
import { download, setLocalNotify, upload } from '../parts/files/local'
import { PasteSheet, type How } from '../parts/files/PasteSheet'
import { TransferRow, useStopCopy } from '../parts/files/TransferRow'
import { FileSheet } from '../parts/FileSheet'
import { Header } from '../parts/Header'
import { NoClusters } from '../parts/NoClusters'
import { ActionSheet, BackLayer, useToast, type SheetAction } from '../ui'

export function FilesManager({ tabs }: { tabs?: ReactNode }) {
  const toast = useToast()
  const goPage = useGo()
  const params = usePageParams()  // opened from elsewhere: a job's folder, a project
  useLayoutEffect(() => {  // opened for a cluster and folder: go there
    if (params.cluster && params.path) memory.paths[params.cluster] = params.path
    if (params.cluster) setActiveCluster(params.cluster)
  }, [params.cluster, params.path])
  const { clusters, sessions, cluster: active, session, connected, error: clustersError } = useActiveCluster()
  const cluster = memory.cluster = active?.id ?? ''
  const [sort, setSortState] = useState<Sort>(memory.sort)
  const [dialog, setDialog] = useState<ReactNode>(null)
  const [menu, setMenu] = useState<{ entry: Entry | null } | null>(null)
  const clip = useClip()
  const folderPress = useFolderPress(() => setMenu({ entry: null }))
  const close = () => setDialog(null)
  const setSort = (s: Sort) => { memory.sort = s; setSortState(s) }

  const here = active ? shortName(active) : cluster
  const { listing, path, loading, error, places, selected, pickRows, go } = useListing(cluster, connected, clusters)
  // one row at a time on a phone; the desktop picks several (the shared list keeps them as a set)
  const setSelected = (name: string | null) => pickRows(new Set(name ? [name] : []), name)
  const entries = listing ? sorted(listing.entries, sort) : []
  const entry = entries.find((e) => e.name === selected) ?? null
  const refresh = () => go(path)
  const done = (msg: string) => () => { toast(msg); refresh() }
  const failed = (e: Error) => toast(t('phone.files.failed', { error: e.message }))

  useLayoutEffect(() => setLocalNotify(toast), [toast])
  const transfers = useTransfers((x) => {
    if (!x.error && path) refresh()  // it may have landed here
    if (x.error || x.title.includes('this computer')) return  // uploads and downloads speak for themselves (local.ts)
    toast(x.note || t('phone.files.copyDone', { name: x.title.split(':')[0] }))
  })
  const running = transfers.items.filter((t) => !t.finished)
  const [stopCopy, stopDialog] = useStopCopy(transfers.x)

  const layer = (node: ReactNode) => setDialog(<BackLayer onBack={close}>{node}</BackLayer>)
  const open = (e: Entry) => {
    if (isDir(e)) { go(join(path, e.name)); return }
    layer(<FileSheet cluster={cluster} path={join(path, e.name)} size={e.size} onClose={close}
      onEdit={isText(e) ? () => { close(); edit(e) } : undefined}
      onDownload={() => download(cluster, join(path, e.name))}
      onShare={() => download(cluster, join(path, e.name), 'share')} />)
  }
  // a Markdown file opens ready to type in (it shows as its page until then)
  const edit = (e: Entry) => goPage('code', { cluster, path: join(path, e.name), ...(isMarkdown(e.name) ? { md: 'edit' } : {}) })
  const rename = (e: Entry) => layer(
    <NameDialog title={t('phone.files.renameTitle', { name: e.name })} action={t('common.rename')} initial={e.name}
      onClose={close} onDone={(n) => call('files.rename', { cluster, path: join(path, e.name), name: n })
        .then(done(t('phone.files.renamed', { name: n }))).catch(failed)} />)
  const newFolder = () => {
    if (!connected || !path) return
    layer(<NameDialog title={t('phone.files.newFolder')} action={t('phone.files.create')} onClose={close}
      onDone={(n) => call('files.mkdir', { cluster, path, name: n })
        .then(done(t('phone.files.created', { name: n }))).catch(failed)} />)
  }
  const remove = (e: Entry) => layer(
    <ConfirmDialog title={t('phone.files.deleteTitle', { name: e.name })} action={t('common.delete')} onClose={close}
      text={t(isDir(e) ? 'phone.files.deleteFolder' : 'phone.files.deleteFile', { cluster: here })}
      onYes={() => call('files.delete', { cluster, path: join(path, e.name) })
        .then(done(t('phone.files.deleted', { name: e.name }))).catch(failed)} />)
  const zip = (e: Entry) => {
    const p = join(path, e.name)
    if (kind(e) === 'archive') {
      toast(t('phone.files.extracting', { name: e.name }))
      extractHere(cluster, p).then((went) => went && done(t('phone.files.extracted', { name: e.name }))()).catch(failed)
    } else {
      toast(t('phone.files.zipping', { name: e.name, cluster: here }))
      call<string>('files.zip', { cluster, path: p })
        .then((zip) => done(t('phone.files.zipped', { name: e.name, zip }))()).catch(failed)
    }
  }
  const copyPath = (e: Entry | null) => {
    const p = e ? join(path, e.name) : path
    copyText(p).then((ok) => toast(ok ? t('phone.files.pathCopied', { path: p }) : t('common.couldNotCopy')))
  }
  const copy = (e: Entry) => setClip({ cluster, clusterName: here, path: join(path, e.name), name: e.name, folder: isDir(e) })
  const notHere = () => toast(t('phone.files.moveNotHere'))
  const folderOf = (e: Entry | null) => (e && isDir(e) ? join(path, e.name) : path)
  const tool = (start: 'vscode' | 'claude', folder: string) => goPage('agents', { cluster, folder, start })

  const startCopy = (skip: string[], how: How, total: number) => {
    const c = clip
    if (!c) return
    void copyInto({ cluster, dir: path }, [c], { skip, how, total }, {
      started: () => toast(c.cluster === cluster ? t('phone.files.copying', { name: c.name })
        : how === 'globus' ? t('phone.files.sentToGlobus') : t('phone.files.copyingBelow')),
      failed: (e) => toast(t('phone.files.couldNotStart', { error: e.message })),
      none: toast,
    }).then((went) => { if (went) setClip(null) })  // closing the question keeps it aside
  }
  const paste = () => {
    if (!clip) return
    if (!connected || !path) { toast(t('phone.files.openFolderFirst')); return }
    if (!sessions[clip.cluster]?.connected) {
      toast(t('phone.files.connectFirst', { cluster: clip.clusterName }))
      return
    }
    if (clip.cluster === cluster) startCopy([], 'laptop', 0)
    else setDialog(<PasteSheet clip={clip} dstName={here} dstDir={path} onClose={close} onGo={startCopy} />)
  }

  const act = (a: Action, e: Entry | null = entry) => {
    if (!e) return
    const actions: Record<Action, (e: Entry) => void> = { open, download: (x: Entry) => download(cluster, join(path, x.name)),
      rename, zip, delete: remove, copy, move: notHere }
    actions[a](e)
  }
  const on = menu?.entry ?? null  // what was pressed; null: the folder itself
  const downloadOn = () => act('download', on)  // Share goes after this item (found by its action, not its words)
  const items: SheetAction[] = menu ? menuFor(on, !!clip, {
    open: () => act('open', on), edit: () => on && edit(on), copyPath: () => copyPath(on),
    download: downloadOn, rename: () => act('rename', on), zip: () => act('zip', on),
    copy: () => act('copy', on), move: notHere, delete: () => act('delete', on), newFolder,
    upload: () => upload(cluster, path), paste,
    vscode: () => tool('vscode', folderOf(on)), claude: () => tool('claude', folderOf(on)),
    code: () => goPage('code', { cluster, folder: folderOf(on) }),
  }).flat().flatMap((m): SheetAction[] => [{ label: m.label, danger: m.danger, onPick: m.onClick },
    ...(m.onClick === downloadOn && on && !isDir(on)
      ? [{ label: t('phone.files.share'), onPick: () => download(cluster, join(path, on.name), 'share') }] : [])]) : []

  let body
  if (clusters && !clusters.length) body = <NoClusters />
  else if (clustersError && !clusters) {
    body = <p className="p-8 text-bad">{t('phone.files.couldNotLoadClusters', { error: clustersError })}</p>
  }
  else if (!clusters || !active) body = <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  else if (!connected) body = <NotConnected cluster={active} session={session} what={t('phone.files.what')} />
  else if (!listing) {
    body = error ? <EmptyState icon={FolderX} title={t('phone.files.couldNotOpen')} text={error} />
      : <div className="grid h-full place-items-center"><Spinner size={24} /></div>
  } else if (!entries.length) {
    body = <div className="h-full" {...folderPress}><EmptyState icon={FolderOpen} title={t('phone.files.empty')} /></div>
  }
  else body = <FileList entries={entries} sort={sort} onSort={setSort} selected={selected} onSelect={setSelected}
    onOpen={open} onMenu={(e) => setMenu({ entry: e })} />

  return (
    <div className="flex h-full flex-col bg-window">
      <Header title={t('phone.files.title')} chip={<ClusterPicker />} />
      {tabs}
      {connected && <div className="[&_[aria-label=Preview]]:hidden">
        <PathBar path={path} connected={connected} loading={loading} places={places}
          preview={false} onPreview={() => {}}
          onGo={go} onUp={() => path && go(parent(path))} onRefresh={refresh} onNewFolder={newFolder}
          onUpload={() => path && upload(cluster, path)} />
      </div>}
      {connected && <div className="px-4"><ScratchBanner cluster={cluster} path={path} places={places}
        onOpen={() => goPage('backup', { cluster, step: 'plan' })} /></div>}
      {clip && <ClipBanner held={{ items: [clip], move: false }} canPaste={connected && !!path} onPaste={paste} onDrop={() => setClip(null)} />}
      <div className="flex min-h-0 flex-1 flex-col">{body}</div>
      {/* the desktop's bar, its buttons tall enough for a finger */}
      {connected && <div className="overflow-x-auto [scrollbar-width:none] [&_button]:h-11 [&>div]:h-12"><ActionBar picked={entry ? [entry] : []} count={listing ? entries.length : null}
        onAction={(a) => act(a)} /></div>}
      {running.length > 0 && <div className="max-h-[188px] shrink-0 divide-y divide-line overflow-y-auto border-t border-line bg-window">
        {running.map((t) => <TransferRow key={t.id} t={t} onX={stopCopy} />)}</div>}
      {stopDialog}
      {menu && <ActionSheet title={on?.name ?? (basename(path) || path)} actions={items} onClose={() => setMenu(null)} />}
      {dialog}
    </div>
  )
}
