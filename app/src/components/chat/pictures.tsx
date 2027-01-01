// Pictures pasted into the chat (2026-12-06, the owner: the path in the box looked bad, "so she can click on it and
// see what she pasted"). Above the box while you write, and in your messages after: a small picture, and a click
// shows it whole. The ones pasted on this computer show at once; others (after a restart, or from another computer)
// come from the cluster, where they are kept 7 days.
import { ImageOff, Loader2, X } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { OnTop } from '../ui/OnTop'
import { useEscape } from '../ui/useEscape'

/** cluster and path -> the picture, as this computer has it (pasted here) or read from the cluster; the last ones only */
const known = new Map<string, Promise<string | null>>()
const KEPT = 40
const keyOf = (cluster: string, path: string) => `${cluster}:${path}`
function keep(key: string, got: Promise<string | null>) {
  known.delete(key)  // it goes to the end: the newest
  known.set(key, got)
  for (const old of known.keys()) { if (known.size <= KEPT) break; known.delete(old) }
}

/** A picture pasted here: shown from this computer, never read back from the cluster. */
export function rememberPicture(cluster: string, path: string, url: string) {
  keep(keyOf(cluster, path), Promise.resolve(url))
}

/** again: read now even when it is known, for a file that an agent may have drawn anew under the same name. */
function load(cluster: string, path: string, again = false): Promise<string | null> {
  const key = keyOf(cluster, path)
  let got = again ? undefined : known.get(key)
  if (!got) {
    const mine = call<{ kind: string; mime: string; data?: string }>('files.read', { cluster, path })
      .then((f) => (f.kind === 'image' && f.data ? `data:${f.mime};base64,${f.data}` : null))
      .catch(() => null)  /* quiet: not connected now; it shows as gone, and is read again next time */
      .then((u) => { if (!u && known.get(key) === mine) known.delete(key); return u })  // none: tried again next time
    got = mine
    keep(key, mine)
  }
  return got
}

/** The picture at path: its address, null while it comes, or 'gone' (deleted after 7 days, or no connection). */
function usePicture(cluster: string, path: string, url?: string, again = false): string | null | 'gone' {
  const [src, setSrc] = useState<string | null | 'gone'>(url ?? null)
  useEffect(() => {
    if (url) { setSrc(url); return }
    let live = true
    const had = again ? known.get(keyOf(cluster, path)) : undefined  // shown while the new one comes, so nothing jumps
    void had?.then((u) => { if (live && u) setSrc((now) => now ?? u) })
    void load(cluster, path, again).then((u) => { if (live) setSrc(u ?? 'gone') })
    return () => { live = false }
  }, [cluster, path, url, again])
  return src
}

/** The picture whole, over the app: nothing but the picture (its file name means nothing to you, 2026-12-06 owner:
 *  "why do you show the name"). x, Esc or a click beside it closes it. */
function Whole({ src, onClose }: { src: string; onClose: () => void }) {
  useEscape(onClose)
  return (
    <OnTop>
      <div role="dialog" aria-modal="true" aria-label={t('terminals.chat.picture.alt')} onMouseDown={onClose}
        className="dialog-scrim fixed inset-0 z-40 grid place-items-center bg-scrim p-6">
        <img src={src} alt={t('terminals.chat.picture.alt')} onMouseDown={(e) => e.stopPropagation()}
          className="dialog-in max-h-[88vh] max-w-full rounded-lg object-contain shadow-[var(--shadow-dialog)]" />
        <button onClick={onClose} aria-label={t('common.close')}
          className="absolute top-4 right-4 grid size-9 place-items-center rounded-full bg-window text-dim shadow-[var(--shadow-dialog)] hover:text-fg">
          <X size={18} /></button>
      </div>
    </OnTop>
  )
}

/** One picture, small (big: as in a message, its own shape); a click shows it whole. url: already here (just pasted); busy: still going up. */
export function Thumb({ cluster, path, url, busy = false, big = false, onRemove }: { cluster: string; path: string; url?: string
  busy?: boolean; big?: boolean; onRemove?: () => void }) {
  const src = usePicture(cluster, path, url)
  const [open, setOpen] = useState(false)
  const label = t('terminals.chat.picture.open')
  return (
    <div className={`group relative ${big ? 'max-w-full' : 'size-16 shrink-0'}`}>
      <button onClick={() => src && src !== 'gone' && setOpen(true)} aria-label={label} title={label}
        className={`grid place-items-center overflow-hidden rounded-lg border border-line-strong bg-control ${big ? 'h-40 max-w-full min-w-16' : 'size-16'}`}>
        {src && src !== 'gone'
          ? <img src={src} alt={t('terminals.chat.picture.alt')} className={`${big ? 'h-40 w-auto max-w-full object-contain' : 'size-full object-cover'} ${busy ? 'opacity-50' : ''}`} />
          : src === 'gone' ? <ImageOff size={18} className="text-dim" aria-label={t('terminals.chat.picture.gone')} />
          : <Loader2 size={16} className="animate-spin text-dim" />}
        {busy && src && src !== 'gone' && <Loader2 size={16} className="absolute animate-spin text-fg" />}
      </button>
      {onRemove && <button onClick={onRemove} aria-label={t('terminals.chat.picture.remove')}
        className="absolute -top-1.5 -right-1.5 grid size-5 place-items-center rounded-full border border-line-strong bg-window text-dim hover:text-fg">
        <X size={12} /></button>}
      {open && src && src !== 'gone' && <Whole src={src} onClose={() => setOpen(false)} />}
    </div>
  )
}

/** The pictures of one message of yours, in a row. */
export function Pictures({ cluster, paths }: { cluster: string; paths: string[] }) {
  if (!paths.length) return null
  return <div className="flex flex-wrap justify-end gap-1.5">{paths.map((p, i) => <Thumb key={`${i}-${p}`} cluster={cluster} path={p} big />)}</div>
}

/** A picture in an agent's reply (![words](file.png)): read from the chat's folder on the cluster; a click shows it whole. */
export function ReplyPicture({ cluster, path, alt }: { cluster: string; path: string; alt: string }) {
  const src = usePicture(cluster, path, undefined, true)
  const [open, setOpen] = useState(false)
  if (!src || src === 'gone') return <span className="md-img-missing" title={path}>{src && <ImageOff size={14} aria-hidden />}{alt || path}</span>
  return <>
    <button type="button" onClick={() => setOpen(true)} title={t('terminals.chat.picture.open')} className="block max-w-full">
      <img src={src} alt={alt || t('terminals.chat.picture.alt')} className="max-h-80 w-auto max-w-full rounded-lg border border-line-strong" /></button>
    {open && <Whole src={src} onClose={() => setOpen(false)} />}
  </>
}
