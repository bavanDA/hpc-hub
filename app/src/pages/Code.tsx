import { PanelLeftOpen } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { setActiveCluster, useActiveCluster } from '../components/clusters/active'
import { shortName } from '../components/clusters/loginCopy'
import { runningCount, unseenCount, useAsks } from '../components/code/ask'
import { AskPanel } from '../components/code/desktop/AskPanel'
import { BannerRow } from '../components/code/desktop/Banner'
import { CompareDialog } from '../components/code/desktop/Compare'
import { EditorPane } from '../components/code/desktop/EditorPane'
import { FileBar } from '../components/code/desktop/FileBar'
import { FindBar } from '../components/code/desktop/FindBar'
import { useFolderSessions } from '../components/code/desktop/folderSessions'
import { GoToFile } from '../components/code/desktop/GoToFile'
import { closeFolderTerminals } from '../components/code/desktop/panel'
import { folderName, inside } from '../components/code/desktop/paths'
import { followRoot } from '../components/code/desktop/treeNav'
import { readOnlyKeys } from '../components/code/desktop/readOnly'
import { SizeHint } from '../components/code/desktop/SizeHint'
import { Start } from '../components/code/desktop/Start'
import { StatusLine, type Look } from '../components/code/desktop/StatusLine'
import { Switcher } from '../components/code/desktop/Switcher'
import { Tabs } from '../components/code/desktop/Tabs'
import { TerminalPanel } from '../components/code/desktop/TerminalPanel'
import { TerminalToggle } from '../components/code/desktop/TerminalToggle'
import { andList, lineCount, parentDir } from '../components/code/desktop/text'
import { time } from '../components/code/desktop/time'
import { TreePane } from '../components/code/desktop/TreePane'
import { useBanners } from '../components/code/desktop/useBanners'
import { useFollow } from '../components/code/desktop/useFollow'
import { useHere } from '../components/code/desktop/useHere'
import { useJobSize } from '../components/code/desktop/useJobSize'
import { usePageKeys } from '../components/code/desktop/usePageKeys'
import { usePlaces } from '../components/code/desktop/usePlaces'
import { useSave } from '../components/code/desktop/useSave'
import { useTerminalPanel } from '../components/code/desktop/useTerminalPanel'
import { openFolder, rememberFolder } from '../components/code/desktop/workspace'
import { discardDraft } from '../components/code/drafts'
import type { EditorHandle } from '../components/code/Editor'
import { detect, detectIndent, type Lang } from '../components/code/languages'
import { withFix } from '../components/code/sbatchEdit'
import { submitOnce } from '../components/code/submitting'
import { isMac } from '../components/app/platform'
import { ImageDialog } from '../components/files/ImageDialog'
import { kindOf } from '../components/files/format'
import { closeFile, getFile, isDirty, openFile, reloadFile, replaceText, selectFile, setCursor, useCode }
  from '../components/code/store'
import { undoAgentChange } from '../components/code/watch'
import { isMarkdown, isPreviewKey, lastMdMode, MD_MODES, rememberMdMode, toggledMode, type MdMode }
  from '../components/markdown/viewMode'
import { FolderPicker } from '../components/projects/FolderPicker'
import { AlertDialog } from '../components/ui/AlertDialog'
import { IconButton } from '../components/ui/IconButton'
import { useToast } from '../components/useToast'
import { t } from '../i18n'
import { useGo, usePageParams } from '../nav'
import { call } from '../rpc'
import type { AskKind } from '../types/code'

let treeShown = true  // the files on the left, shown or hidden; kept while you visit other pages

/** A light editor for files on the clusters: tree, tabs, editor, terminals and the Ask panel. */
export function Code() {
  const toast = useToast()
  const [tree, setTreeState] = useState(treeShown)
  const setTree = (on: boolean) => { treeShown = on; setTreeState(on) }
  const go = useGo()
  const params = usePageParams()
  const { clusters, sessions, cluster: active } = useActiveCluster()
  const { files, current } = useCode()
  const { asks } = useAsks()
  const cluster = active?.id ?? ''
  const [root, setRootState] = useState(() => openFolder(cluster))  // the open folder, '' for none
  const places = usePlaces(cluster)
  const { panel, setPanel, height, setHeight } = useTerminalPanel(root)
  const handle = useRef<EditorHandle | null>(null)
  const [find, setFind] = useState<string | null>(null)       // the bar is open, with this to start
  const [goTo, setGoTo] = useState(false)
  const [ask, setAsk] = useState<{ kind: AskKind; id: string | null } | null>(null)
  const [selection, setSelection] = useState<{ from: number; to: number; count: number }>({ from: 0, to: 0, count: 0 })
  const [look, setLook] = useState<Look>({ lang: '', indent: '', line: 1, col: 1, selected: 0 })
  const [lang, setLang] = useState<Lang | null>(null)
  const [mdMode, setMdModeState] = useState<MdMode>(lastMdMode)  // how a Markdown file shows, as you last chose
  const setMd = useCallback((m: MdMode) => { rememberMdMode(m); setMdModeState(m) }, [])
  const { banners, dropBanner } = useBanners(files)
  const [dialog, setDialog] = useState<ReactNode>(null)
  const close = useCallback(() => setDialog(null), [])

  const file = files.find((f) => f.key === current) ?? null
  const md = file && !file.viewer && !file.loading && !file.error && isMarkdown(file.path) ? mdMode : null
  const { follow, add: addFollow, toggle: toggleFollow } = useFollow(file)
  const name = (id: string) => shortName(clusters?.find((c) => c.id === id) ?? { name: id })
  const connected = !!sessions[cluster]?.connected
  const { save, compare, takeTheirs } = useSave({ current, name, dropBanner, setDialog, close })
  const here = useHere()
  const size = useJobSize(file, !!file?.writable && detect(file.path, file.saved).id === 'slurm'
    && !!sessions[file.cluster]?.connected)

  const setRoot = useCallback((path: string) => {
    rememberFolder(cluster, path)
    setRootState(path)
  }, [cluster])
  useEffect(() => { setRootState(openFolder(cluster)) }, [cluster])
  /** The tree moves (up one level, a file's folder): the open folder changes, the recent ones don't. */
  const moveRoot = useCallback((path: string) => {
    rememberFolder(cluster, path, false)
    setRootState(path)
  }, [cluster])
  const project = root ? folderName(root, places.home, places.projects) : ''

  const live = active && connected && root
    ? { id: cluster, name: active.name, node: sessions[cluster]?.node ?? '', job: sessions[cluster]?.job ?? '' } : null
  const terminals = useFolderSessions(live, root)

  // opened from elsewhere: a file (Files' Edit, a job's output), or a folder (a project)
  useEffect(() => {
    if (params.cluster) setActiveCluster(params.cluster)
    if (params.cluster && params.folder) { rememberFolder(params.cluster, params.folder); setRootState(params.folder) }
    if (MD_MODES.includes(params.md as MdMode)) setMd(params.md as MdMode)  // Files' Edit in Code: Split
    if (params.cluster && params.path) {
      const key = `${params.cluster}:${params.path}`
      if (params.readonly) readOnlyKeys.add(key)
      if (params.follow) addFollow(key)
      show(params.cluster, params.path, params.line ? Number(params.line) : undefined)
    }
  }, [params])  // eslint-disable-line react-hooks/exhaustive-deps

  // the tree follows the file you open (the tree, Go to file, a link, Ask, a tab): one outside its folder moves it
  // to the closest folder you know that holds it, else to the file's own folder (2026-12-01: "when I open a PDF,
  // this place didn't change"). The file open when the page opens leaves your folder as it was.
  const followed = useRef(file?.key)
  useEffect(() => {
    if (!file || file.key === followed.current) return
    followed.current = file.key
    if (file.cluster !== cluster || (root && inside(file.path, root))) return
    const known = [places.home, ...places.projects.map((p) => p.path), ...places.recent]
    moveRoot(followRoot(file.path, root, known))
  }, [file?.key])  // eslint-disable-line react-hooks/exhaustive-deps

  // text that changed from outside the editor (a reload, an accepted change, a restored draft) goes into it
  useEffect(() => {
    const h = handle.current
    if (!file || !h) return
    if (h.text() !== file.text) h.applyText(file.text, { undoable: isDirty(file) })
    if (follow.has(file.key)) h.goto(lineCount(file.text))
  }, [file?.key, file?.version])  // eslint-disable-line react-hooks/exhaustive-deps

  const closeTab = (key: string) => {
    const f = getFile(key)
    if (!f) return
    if (!isDirty(f)) { closeFile(key); dropBanner(key); return }
    setDialog(<AlertDialog title={t('code.page.closeUnsaved', { name: f.name })} keep={t('code.page.keepOpen')}
      act={t('code.page.closeWithoutSaving')}
      onClose={close} onAct={() => { close(); closeFile(key); dropBanner(key); void discardDraft(f.cluster, f.path) }}>
      {t('code.page.editsLost')}</AlertDialog>)
  }

  // Closing the project closes its files (asking first about unsaved ones) and its terminal tabs; then next opens
  const closeProject = (next = '') => {
    const was = root
    const mine = files.filter((f) => f.cluster === cluster && inside(f.path, was))
    const unsaved = mine.filter(isDirty)
    const finish = () => {
      for (const f of mine) { closeFile(f.key); dropBanner(f.key) }
      for (const f of unsaved) void discardDraft(f.cluster, f.path)
      closeFolderTerminals(cluster, was)
      setRoot(next)
    }
    if (!unsaved.length) return finish()
    setDialog(<AlertDialog title={t('code.page.closeUnsaved', { name: project })} keep={t('code.page.keepOpen')}
      act={t('code.page.closeWithoutSaving')} onClose={close} onAct={() => { close(); finish() }}>
      {t('code.page.editsToLost', { names: andList(unsaved.map((f) => f.name)) })}</AlertDialog>)
  }
  const openProject = (path: string) => { if (path !== root) closeProject(path) }
  const browse = () => active && setDialog(
    <FolderPicker cluster={{ id: cluster, name: active.name, connected }} start={root || '~'} onClose={close}
      projects={places.projects.map((p) => ({ label: p.name, path: p.path }))} onPick={openProject} />)
  const switcher = (
    <Switcher name={project || t('code.page.openProject')} open={root} home={places.home} projects={places.projects}
      recent={places.recent} onOpen={openProject} onBrowse={browse} onClose={root ? () => closeProject() : undefined} />
  )

  const submit = async () => {
    if (!file) return
    await submitOnce(file, async () => {
      if (isDirty(file) && !(await save())) return
      try {
        const r = await call<{ job_id: string }>('jobs.submit', { cluster: file.cluster, path: file.path })
        toast(t('code.page.submitted', { id: r.job_id }),
          { action: { label: t('code.page.openJobs'), run: () => go('jobs', { cluster: file.cluster }) } })
      } catch (e) {
        toast(t('code.page.couldNotSubmit', { error: (e as Error).message }), { kind: 'error' })
      }
    })
  }

  // to this computer as it is on the cluster: the open file's edits are saved first, as for Submit
  const toHere = async (how: 'browse' | 'download', c: string, path: string) => {
    if (file && file.cluster === c && file.path === path && isDirty(file) && !(await save())) return
    void here[how](c, path)
  }

  // a picture opens in its viewer, as on the Files page, and a PDF in a tab of its own with the PDF viewer (store.ts);
  // the editor only said "Not a text file" for them (2026-12-01: main.pdf opened as an empty read-only text)
  const show = (c: string, path: string, line?: number) => {
    const k = kindOf(path)
    if (k === 'image') setDialog(<ImageDialog cluster={c} path={path} onClose={close} />)
    else void openFile(c, path, line)
  }
  const openPath = (path: string) => show(cluster, path)
  // Find looks in the text: from the page alone it shows the text beside it (Split)
  const openFind = () => {
    if (file?.viewer) return
    if (md === 'preview') setMd('split')
    setFind(handle.current?.selection().text.split('\n')[0] ?? '')
  }
  usePageKeys({ goTo: () => cluster && setGoTo(true), save: file ? () => void save() : undefined,
    find: file ? openFind : undefined })
  // Ctrl+Shift+V: a Markdown file's page, or back to its text (not in a terminal, where it pastes)
  useEffect(() => {
    if (!md) return
    const key = (e: KeyboardEvent) => {
      if (e.defaultPrevented || !isPreviewKey(e, isMac)) return
      e.preventDefault()
      setMd(toggledMode(md))
    }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [md, setMd])

  const onSelection = () => {
    const h = handle.current
    const v = h?.view()
    if (!h || !v || !file) return
    const sel = h.selection()
    const head = v.state.selection.main.head
    const line = v.state.doc.lineAt(head)
    setCursor(file.key, { line: line.number, col: head - line.from })
    setSelection({ from: sel.fromLine, to: sel.toLine, count: sel.empty ? 0 : sel.text.length })
    setLook((l) => ({ ...l, line: line.number, col: head - line.from + 1, selected: sel.empty ? 0 : sel.text.length }))
  }
  const onLanguage = (l: Lang) => {
    setLang(l)
    const ind = file ? detectIndent(file.text, l.id) : { tabs: false, size: 4 }
    setLook((x) => ({ ...x, lang: l.name, indent: ind.tabs ? t('code.page.tabs') : t('code.page.spaces', { n: ind.size }) }))
  }

  const banner = file ? banners[file.key] : undefined
  void asks  // redraw the badge as asks change

  return (
    <div className="flex h-full min-h-0 bg-window">
      {tree ? <TreePane cluster={cluster} active={active} session={sessions[cluster]} root={root} home={places.home}
        switcher={switcher} onRoot={moveRoot} onHide={() => setTree(false)}
        current={file?.cluster === cluster ? file.path : null} onGoTo={() => setGoTo(true)} onOpen={openPath}
        onOther={(p) => go('files', { cluster, path: parentDir(p) })}
        onBrowse={(p) => void toHere('browse', cluster, p)} onDownload={(p) => void toHere('download', cluster, p)} />
        : <div className="flex shrink-0 flex-col items-center border-r border-line px-1 py-2">
            <IconButton icon={PanelLeftOpen} label={t('code.page.showFiles')} onClick={() => setTree(true)} />
          </div>}

      <section className="flex min-w-0 flex-1 flex-col">
        {files.length > 0 && <Tabs files={files} current={current} clusterName={name} onPick={selectFile}
          onClose={closeTab} />}
        {file && <FileBar file={file} selection={selection} slurm={lang?.id === 'slurm'}
          following={follow.has(file.key)} asking={!!ask} badge={runningCount() || unseenCount()}
          md={md} onMd={setMd}
          onExplain={() => setAsk({ kind: 'explain', id: null })} onSubmit={submit}
          onFollow={() => toggleFollow(file.key)}
          onReload={() => (isDirty(file) ? void compare(file, 'merge') : void reloadFile(file.key))}
          onFind={openFind} onAsk={() => setAsk(ask ? null : { kind: 'free', id: null })} onSave={() => void save()}
          onBrowse={() => void toHere('browse', file.cluster, file.path)}
          onDownload={() => void toHere('download', file.cluster, file.path)} />}
        {file && banner && <BannerRow file={file} banner={banner} clusterName={name(file.cluster)}
          onDismiss={() => dropBanner(file.key)} onReload={() => takeTheirs(file)}
          onCompare={() => void compare(file, 'merge')}
          onUndo={async (before) => {
            const ok = await undoAgentChange(file.key, before)
            if (!ok) toast(t('code.page.changedAgain', { name: file.name }))
            dropBanner(file.key)
          }}
          onSaveAgain={() => { dropBanner(file.key); void save('') }}
          onRestore={(d) => { replaceText(file.key, d.text); dropBanner(file.key) }}
          onCompareDraft={(d) => setDialog(<CompareDialog
            title={t('code.page.draftTitle', { name: file.name, time: time(d.at) })}
            path={file.path} base={file.text} mine={d.text} useLabel={t('code.page.putInEditor')} onClose={close}
            note={t('code.page.draftNote')}
            onUse={(text) => { replaceText(file.key, text); dropBanner(file.key) }} />)}
          onDiscardDraft={(d) => { void discardDraft(d.cluster, d.path); dropBanner(file.key) }} />}
        {file && <SizeHint advice={size.advice} onFix={(fix) => {
          const text = withFix(file.text, fix)
          replaceText(file.key, text)
          size.check(text)
        }} />}
        {file && !file.writable && !file.loading && !file.error && !file.viewer && (
          <p className="shrink-0 border-b border-line bg-window px-4 py-1.5 text-sm text-dim">
            {t('code.page.readOnly', { reason: file.readonlyReason || t('code.page.cantChange') })}</p>
        )}
        {file && find !== null && <FindBar view={() => handle.current?.view() ?? null} editable={file.writable}
          start={find} onClose={() => { setFind(null); handle.current?.focus() }} />}

        <EditorPane file={file} connected={connected} following={!!file && follow.has(file.key)} handle={handle}
          md={md} cursor={look.line} onOpen={(p, line) => file && show(file.cluster, p, line)}
          start={!file && !root ? <Start home={places.home} projects={places.projects} recent={places.recent}
            onOpen={openProject} onBrowse={browse} /> : null}
          onGoTo={() => setGoTo(true)} onSave={() => void save()} onFind={openFind} onSelection={onSelection}
          onLanguage={onLanguage} />
        {root && panel && <TerminalPanel cluster={cluster} live={live} folder={root} name={project} home={places.home}
          sessions={terminals} height={height} onHide={() => setPanel(false)} onHeight={setHeight} />}
        {(root || (file && !file.loading)) && <StatusLine file={file} look={look} folder={root || undefined}
          page={md === 'preview'}
          left={root ? <TerminalToggle shown={panel} count={terminals.here.length} onToggle={() => setPanel(!panel)} />
            : undefined} />}
      </section>

      {ask && (
        <AskPanel kind={ask.kind} askId={ask.id} onAsk={(id) => setAsk({ kind: ask.kind, id })}
          onClose={() => setAsk(null)} logText={() => file?.text ?? ''}
          onOpenFile={(c, p) => show(c, p)}
          context={file ? { cluster: file.cluster, path: file.path,
            ...(selection.count > 0 ? { from_line: selection.from, to_line: selection.to } : {}) } : null} />
      )}
      {goTo && cluster && <GoToFile cluster={cluster} root={root || '~'} onOpen={openPath} onClose={() => setGoTo(false)} />}
      {dialog}
    </div>
  )
}
