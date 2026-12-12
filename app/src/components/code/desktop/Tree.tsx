import { ChevronDown, ChevronRight, CornerLeftUp, File, FileCode2, FileImage, FileText, Folder, FolderOpen }
  from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'

import { t, tn, tx } from '../../../i18n'
import { call } from '../../../rpc'
import { inTauri, isMac } from '../../app/platform'
import { useTransfers } from '../../files/useTransfers'
import { noted } from '../../report/recent'
import { useToast } from '../../useToast'
import { dropDir, isPasteKey, logical, pasteDir, typing, uploading } from './treeDrop'
import type { Entry, Listing } from '../../../types/files'
import { basename, isDir, join, kind, parent } from '../../files/format'
import { Spinner } from '../../ui/Spinner'
import { inside } from './paths'
import { TreeBar } from './TreeBar'
import { canMove, dragged, farEnough } from './treeMove'
import { opens, pick, unfold, upOne, type Picked } from './treeNav'
import { useTreeMenu } from './useTreeMenu'

type Node = { entries: Entry[] | null; error: string }

const byName = (a: Entry, b: Entry) =>
  Number(isDir(b)) - Number(isDir(a)) || a.name.localeCompare(b.name, undefined, { numeric: true })

const iconOf = (e: Entry, isOpen: boolean) => isDir(e) ? (isOpen ? FolderOpen : Folder)
  : kind(e) === 'image' ? FileImage : kind(e) === 'pdf' ? FileText : opens(e) ? FileCode2 : File

/** The open folder's files: folders open in place, loaded the first time. It follows the open file, unfolding the
 *  folders it is in; ".." and the path line over it move the tree up. */
export function Tree({ cluster, root, home, head, current, onOpen, onOther, onBrowse, onDownload, onRoot }: {
  cluster: string
  root: string                              // the open folder
  home: string
  head: ReactNode
  current: string | null                    // the open file's path, highlighted and shown
  onOpen: (path: string) => void
  onOther: (path: string) => void           // nothing on this page shows it: open it in Files instead
  onBrowse?: (path: string) => void         // a page, in this computer's browser
  onDownload?: (path: string) => void
  onRoot: (path: string) => void            // make this folder the tree's
}) {
  const [nodes, setNodes] = useState<Record<string, Node>>({})
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [hidden, setHidden] = useState(false)
  const [picked, setPicked] = useState<Picked | null>(null)  // several, Ctrl/⌘+click and Shift+click, in one folder
  const clicked = useRef('')  // the row clicked last with no key held: where a Shift+click starts from
  useEffect(() => { setPicked(null); clicked.current = '' }, [cluster, root])
  const toast = useToast()
  const box = useRef<HTMLDivElement>(null)
  const [target, setTarget] = useState<string | null>(null)  // the folder files dragged here would go to
  const sent = useRef(new Map<string, { dir: string; copy: boolean }>())  // upload or copy id: the folder it lands in
  const known = useRef(nodes)
  const now = useRef(current)
  useEffect(() => { known.current = nodes; now.current = current })  // first, so the effects below read them fresh
  const shown = useRef<string | null>(null)  // the open file the tree last unfolded for
  const want = useRef<string | null>(null)   // a row to scroll to once it shows

  const load = useCallback((dir: string) => {
    setNodes((n) => ({ ...n, [dir]: { entries: n[dir]?.entries ?? null, error: '' } }))
    call<Listing>('files.list', { cluster, path: dir })
      .then((l) => setNodes((n) => ({ ...n, [l.path]: { entries: [...l.entries].sort(byName), error: '' } })))
      .catch((e: Error) => setNodes((n) => ({ ...n, [dir]: { entries: n[dir]?.entries ?? [], error: e.message } })))
  }, [cluster])

  /** Unfold the folders path is in and scroll to it; fresh: nothing is loaded yet. */
  const reveal = useCallback((path: string | null, fresh: boolean) => {
    shown.current = path
    const dirs = path ? unfold(path, root) : null
    if (!path || !dirs) return
    setOpen((o) => new Set([...o, ...dirs]))
    dirs.forEach((d) => { if (fresh || !known.current[d]) load(d) })
    if (path.slice(root.length).split('/').some((n) => n.startsWith('.'))) setHidden(true)
    want.current = path
  }, [root, load])

  useEffect(() => {  // another cluster or folder: start again at its top
    setNodes({})
    setOpen(new Set())
    load(root)
    reveal(now.current, true)
  }, [cluster, root, load, reveal])
  useEffect(() => { if (current !== shown.current) reveal(current, false) }, [current, reveal])
  useEffect(() => {  // the row asked for, once it is there
    if (!want.current) return
    const row = [...(box.current?.querySelectorAll<HTMLElement>('[data-path]') ?? [])]
      .find((r) => r.dataset.path === want.current)
    if (row) { row.scrollIntoView({ block: 'nearest' }); want.current = null }
  })

  useTransfers((x) => {
    const s = sent.current.get(x.id)
    if (s === undefined) return
    sent.current.delete(x.id)
    if (x.error) {
      toast(x.cancelled ? t(s.copy ? 'code.tree.copyCancelled' : 'code.tree.uploadCancelled')
        : t(s.copy ? 'code.tree.copyFailed' : 'code.tree.uploadFailed', { error: x.error }))
    } else { toast(t(s.copy ? 'code.tree.copiedTo' : 'code.tree.uploadedTo', { dir: basename(s.dir) })); load(s.dir) }
  })

  // files dragged here from this computer upload into the folder under the pointer
  const drop = useRef({ cluster, carrying: false, upload: (_paths: string[], _dir: string) => {} })
  drop.current.cluster = cluster
  drop.current.upload = (paths, dir) => {
    call<{ id: string }>('files.upload', { cluster, local_paths: paths, remote_dir: dir })
      .then(({ id }) => { sent.current.set(id, { dir, copy: false }); toast(uploading(paths, dir)) })
      .catch((e: Error) => toast(t('code.files.ops.couldNotUpload', { error: e.message })))
  }
  useEffect(() => {
    if (!inTauri) return
    let off: (() => void) | undefined
    let gone = false
    const under = (p: { x: number; y: number }) => {
      const at = logical(p, window.devicePixelRatio)
      return dropDir(document.elementFromPoint(at.x, at.y), box.current)
    }
    import('@tauri-apps/api/webview').then(({ getCurrentWebview }) => getCurrentWebview().onDragDropEvent((ev) => {
      const p = ev.payload
      if (p.type === 'enter') { drop.current.carrying = p.paths.length > 0; setTarget(drop.current.carrying ? under(p.position) : null) }
      else if (p.type === 'over') setTarget(drop.current.carrying ? under(p.position) : null)
      else if (p.type === 'leave') { drop.current.carrying = false; setTarget(null) }
      else if (p.type === 'drop') {
        drop.current.carrying = false
        setTarget(null)
        const dir = under(p.position)
        if (dir && p.paths.length) drop.current.upload(p.paths, dir)
      }
    })).then((f) => { if (gone) f(); else off = f }).catch(noted('Could not listen for files dropped on the tree'))
    return () => { gone = true; off?.() }
  }, [])

  const toggle = (dir: string) => {
    const next = new Set(open)
    if (next.has(dir)) next.delete(dir)
    else {
      next.add(dir)
      if (!nodes[dir]?.entries) load(dir)
    }
    setOpen(next)
  }

  const refresh = () => {
    const dirs = [root, ...open]
    setNodes({})
    dirs.forEach(load)
  }

  const openFile = (path: string, e: Entry) => (opens(e) ? onOpen(path) : onOther(path))
  const menu = useTreeMenu({
    cluster, root, load, onBrowse, onDownload, onRoot, open: openFile, afterMany: () => setPicked(null),
    expand: (dir) => {
      if (dir === root) return
      setOpen((o) => new Set(o).add(dir))
      if (!known.current[dir]?.entries) load(dir)
    },
    forget: (path) => {
      const gone = (p: string) => inside(p, path)
      setOpen((o) => new Set([...o].filter((p) => !gone(p))))
      setNodes((n) => Object.fromEntries(Object.entries(n).filter(([p]) => !gone(p))))
    },
    upload: (paths, dir) => drop.current.upload(paths, dir),
    landed: (id, dir) => sent.current.set(id, { dir, copy: true }),
  })

  /** Files copied on this computer (Explorer, Finder, Files) upload into dir; nothing copied: say how to copy. */
  const pasteFiles = (dir: string) => {
    if (!inTauri) { toast(t('code.tree.pasteNoFiles')); return }
    import('@tauri-apps/api/core').then(({ invoke }) => invoke<string[]>('clipboard_files'))
      .then((paths) => { if (paths.length) drop.current.upload(paths, dir); else toast(t('code.tree.pasteNoFiles')) })
      .catch((e: unknown) => toast(t('code.tree.pasteFailed', { error: String(e) })))
  }

  // Ctrl+V anywhere on the Code page but where you type (the editor, a box, a terminal) pastes copied files into
  // the chosen row's folder, or the open one; the first try had it on the tree's rows only, and with no row chosen
  // nothing happened (2026-12-08 owner: "I ctrl v nothing happend")
  const paste = useRef(() => {})
  paste.current = () => {
    const all = [...(box.current?.querySelectorAll<HTMLElement>('[data-row]') ?? [])]
    const at = all.find((r) => r === document.activeElement)
    pasteFiles(pasteDir(at ? { path: at.dataset.path ?? '', folder: at.dataset.dir !== undefined } : null, root, parent))
  }
  useEffect(() => {
    const onKeyDown = (ev: globalThis.KeyboardEvent) => {
      if (!isPasteKey(ev, isMac) || ev.defaultPrevented || typing(ev.target)) return
      ev.preventDefault()
      paste.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  // a press on a row that goes past a few pixels drags it (and the picked rows with it) onto a folder: treeMove.ts.
  // The label follows the pointer through its ref and the folder under it is looked up once a frame, so the tree
  // isn't drawn again on every move (2026-12-08 owner: "it is working but super laggy and slow")
  const press0 = useRef<{ x: number; y: number; paths: string[]; on: boolean } | null>(null)
  const dragEnded = useRef(0)  // the click that follows a drag's release isn't a click on the row
  const ghost = useRef<HTMLDivElement>(null)
  const [moving, setMoving] = useState<string[] | null>(null)
  const press = (ev: React.PointerEvent, path: string) => {
    if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || !box.current) return
    press0.current = { x: ev.clientX, y: ev.clientY, paths: dragged(path, picked?.paths), on: false }
    let frame = 0, last: string | null = null, at = { x: ev.clientX, y: ev.clientY }
    const under = (x: number, y: number) => dropDir(document.elementFromPoint(x, y), box.current)
    const show = () => {
      frame = 0
      const p = press0.current
      if (!p) return
      if (ghost.current) ghost.current.style.transform = `translate(${at.x + 12}px, ${at.y + 8}px)`
      const dir = under(at.x, at.y)
      const lit = canMove(p.paths, dir, parent) ? dir : null
      if (lit !== last) { last = lit; setTarget(lit) }
    }
    const move = (m: PointerEvent) => {
      const p = press0.current
      if (!p) return
      at = { x: m.clientX, y: m.clientY }
      if (!p.on) {
        if (!farEnough(p, at)) return
        p.on = true
        setMoving(p.paths)
      }
      if (!frame) frame = requestAnimationFrame(show)
    }
    const stop = (m: PointerEvent | null) => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('keydown', esc)
      if (frame) cancelAnimationFrame(frame)
      const p = press0.current
      press0.current = null
      if (!p?.on) return
      setMoving(null)
      setTarget(null)
      dragEnded.current = Date.now()
      const dir = m ? under(m.clientX, m.clientY) : null
      if (canMove(p.paths, dir, parent)) { setPicked(null); menu.moveInto(p.paths.filter((x) => parent(x) !== dir), dir) }
    }
    const up = (m: PointerEvent) => stop(m)
    const esc = (k: globalThis.KeyboardEvent) => { if (k.key === 'Escape') stop(null) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('keydown', esc)
  }

  /** Up and down go along the rows, right unfolds a folder, left folds it or goes to the folder it is in. */
  const onKey = (ev: KeyboardEvent<HTMLDivElement>) => {
    if (ev.key === 'Escape' && picked) { setPicked(null); ev.preventDefault(); return }
    const all = [...(box.current?.querySelectorAll<HTMLElement>('[data-row]') ?? [])]
    const i = all.indexOf(document.activeElement as HTMLElement)
    if (i < 0) return
    const path = all[i].dataset.path ?? ''
    const folder = all[i].dataset.dir !== undefined
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') all[i + (ev.key === 'ArrowDown' ? 1 : -1)]?.focus()
    else if (ev.key === 'ArrowRight' && folder && !open.has(path)) toggle(path)
    else if (ev.key === 'ArrowLeft' && folder && open.has(path)) toggle(path)
    else if (ev.key === 'ArrowLeft') all.find((r) => r.dataset.path === parent(path))?.focus()
    else return
    ev.preventDefault()
  }

  function rows(dir: string, depth: number): ReactNode {
    const n = nodes[dir]
    if (!n || n.entries === null) {
      return <div data-drop={dir} className="flex h-7 items-center gap-2 text-sm text-dim" style={{ paddingLeft: 12 + depth * 14 }}>
        <Spinner size={12} /> {t('code.tree.loading')}</div>
    }
    if (n.error) {
      return <p className="py-1 text-sm text-bad" style={{ paddingLeft: 12 + depth * 14 }}>{n.error}</p>
    }
    const list = n.entries.filter((e) => hidden || !e.name.startsWith('.'))
    if (!list.length) {
      return <p data-drop={dir} className="py-1 text-sm text-dim" style={{ paddingLeft: 12 + depth * 14 }}>{t('code.tree.empty')}</p>
    }
    const siblings = list.map((e) => join(dir, e.name))
    return list.map((e) => {
      const path = join(dir, e.name)
      const chosen = !!picked?.paths.includes(path)
      const isOpen = open.has(path)
      const folder = isDir(e)
      const Icon = iconOf(e, isOpen)
      return (
        <div key={path}>
          <button type="button" title={path} data-drop={folder ? path : dir} data-row data-path={path}
            data-dir={folder ? '' : undefined} aria-expanded={folder ? isOpen : undefined}
            aria-selected={picked ? chosen : undefined}
            onPointerDown={(ev) => press(ev, path)}
            onClick={(ev) => {
              if (Date.now() - dragEnded.current < 300) return  // the release of a drag
              if (ev.ctrlKey || ev.metaKey || ev.shiftKey) {  // pick several, as in a file manager
                ev.preventDefault()
                return setPicked(pick(picked, path, dir, siblings, ev.shiftKey ? 'range' : 'toggle', clicked.current))
              }
              clicked.current = path
              setPicked(null)
              if (folder) toggle(path)
              else openFile(path, e)
            }}
            onContextMenu={(ev) => {
              if (picked && chosen && picked.paths.length > 1) {
                const byPath = new Map(list.map((x) => [join(dir, x.name), x]))
                return menu.showMany(ev, picked.paths.flatMap((p) => byPath.get(p) ? [{ path: p, entry: byPath.get(p)! }] : []))
              }
              setPicked(null)
              menu.show(ev, path, e)
            }}
            className={`flex h-7 w-full items-center gap-1.5 truncate rounded-md pr-2 text-left text-sm
              transition-colors duration-90 hover:bg-hover ${chosen ? 'bg-selected ring-1 ring-accent/50'
                : current === path ? 'bg-selected font-semibold'
                : menu.at === path ? 'bg-hover' : ''}
              ${!folder && !opens(e) ? 'text-dim' : ''} ${folder && target === path ? 'bg-selected ring-2 ring-accent' : ''}`}
            style={{ paddingLeft: 6 + depth * 14 }}>
            {folder ? (isOpen ? <ChevronDown size={14} className="shrink-0 text-dim" />
              : <ChevronRight size={14} className="shrink-0 text-dim" />) : <span className="w-3.5 shrink-0" />}
            <Icon size={14} className={`shrink-0 text-dim`} />
            <span className="truncate">{e.name}</span>
          </button>
          {folder && isOpen && rows(path, depth + 1)}
        </div>
      )
    })
  }

  const up = upOne(root)
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <TreeBar head={head} root={root} home={home} hidden={hidden} onHidden={() => setHidden(!hidden)}
        onUpload={() => menu.uploadInto(root)} onNewFile={() => menu.newFile(root)}
        onNewFolder={() => menu.newFolder(root)} onRefresh={refresh}
        onRoot={onRoot} />
      <div ref={box} data-drop={root} onKeyDown={onKey} onContextMenu={(ev) => menu.show(ev, root, null)}
        className={`min-h-0 flex-1 overflow-auto px-1 pb-2 ${target === root ? 'rounded-md ring-2 ring-accent ring-inset' : ''}`}>
        {up !== null && (
          <button type="button" data-row data-path={up} title={t('code.tree.upTo', { path: up })} aria-label={t('code.tree.up')}
            onClick={() => onRoot(up)}
            className="flex h-7 w-full items-center gap-1.5 rounded-md pr-2 pl-[26px] text-left text-sm
              transition-colors duration-90 hover:bg-hover">
            <CornerLeftUp size={14} className="shrink-0 text-dim" />
            <span>..</span>
          </button>
        )}
        {rows(root, 0)}
        {target && <p className="px-2 pt-2 text-xs text-dim">
          {t(moving ? 'code.tree.moveInto' : 'code.tree.dropInto', { dir: target.split('/').pop() || target })}</p>}
      </div>
      {moving && <div ref={ghost} aria-hidden className="pointer-events-none fixed top-0 left-0 z-50 rounded-md bg-raised
        px-2 py-1 text-sm shadow-[var(--shadow-menu)] will-change-transform">
        {t('code.tree.moving', { what: moving.length === 1 ? basename(moving[0]) : tn('code.files.items',
          moving.length) })}</div>}
      {picked && picked.paths.length > 1 && (
        <div role="status" className="flex shrink-0 items-center gap-1 border-t border-line px-2 py-1 text-xs text-dim">
          <span className="min-w-0 flex-1 truncate">{tx('code.tree.picked', {
            count: <b className="text-text">{tn('code.tree.selected', picked.paths.length)}</b> })}</span>
          <button type="button" onClick={() => setPicked(null)}
            className="h-6 shrink-0 rounded-md px-1.5 font-semibold hover:bg-hover">{t('code.tree.clear')}</button>
        </div>
      )}
      {menu.heldLine}
      {menu.element}
    </div>
  )
}
