import { useCallback } from 'react'

import { t, tn } from '../../i18n'
import { call } from '../../rpc'
import type { Transfer } from '../../types/files'
import { inTauri } from '../app/platform'
import { useToast } from '../useToast'
import { copiedName } from './messages'
import { uploadInto } from './taken'

type Mine = { kind: 'upload' | 'download'; path?: string; open?: boolean }

const HERE = 'this computer'  // in an older backend's English title, the only sign of an upload or download
const mine = new Map<string, Mine>()  // kept across visits to the page
const early = new Map<string, Transfer>()  // finished before files.upload/download answered with its id

/** Files of this computer to upload, picked in its own dialog. */
export async function pickFiles(title: string): Promise<string[]> {
  if (!inTauri) return ['/home/jdoe/Documents/notes.txt']  // design preview
  const { open } = await import('@tauri-apps/plugin-dialog')
  return (await open({ title, multiple: true })) ?? []
}

async function pickFolder(title: string): Promise<string | null> {
  if (!inTauri) return '/home/jdoe/Downloads'
  const { open } = await import('@tauri-apps/plugin-dialog')
  const { downloadDir } = await import('@tauri-apps/api/path')
  const start = await downloadDir().catch(() => undefined)  // quiet: the dialog opens in its usual folder
  return open({ title, directory: true, defaultPath: start })
}

/** Downloads/HPC Hub/<cluster>: where files come to be opened. */
export async function openFolder(cluster: string): Promise<string> {
  if (!inTauri) return `/home/jdoe/Downloads/HPC Hub/${cluster}`
  return call<string>('files.here_folder', { cluster })  // the backend: Tauri finds none when Downloads is home
}

/** Open a document saved under Downloads/HPC Hub with this computer's app for it: 'opened'. A file whose app could
 *  run what is in it (.bat, .lnk, .command, a script, a page...) is shown in its folder instead: 'shown'. */
export const openHere = (path: string) => call<'opened' | 'shown' | null>('files.open_here', { path })

/** Open a page a terminal named, which terminals.page fetched, in this computer's browser. */
export const openPage = (path: string) => call('files.open_page', { path })

/** What to say after openHere answered how: nothing when it opened (an older backend answers null). */
export const openedWords = (how: unknown, path: string) =>
  how === 'shown' ? t('code.files.local.shownNotOpened', { path }) : ''

const base = (p: string) => p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p

export function useLocalFiles(cluster: string, clusterName: string) {
  const toast = useToast()

  const report = useCallback((x: Transfer, m: Mine) => {
    const up = m.kind === 'upload'
    if (x.error) {
      toast(x.cancelled ? t(up ? 'code.files.local.uploadCancelled' : 'code.files.local.downloadCancelled')
        : t(up ? 'code.files.local.uploadFailed' : 'code.files.local.downloadFailed', { error: x.error }))
    } else if (up) {
      toast(x.note || t('code.files.local.uploaded', { name: copiedName(x) }))
    } else if (m.open && m.path && inTauri) {
      openHere(m.path)
        .then((how) => { const said = openedWords(how, m.path ?? ''); if (said) toast(said) })
        .catch((e: Error) => toast(t('code.files.local.savedCouldNotOpen', { path: m.path ?? '', error: e.message ?? String(e) })))
    } else {
      toast(x.note || t('code.files.local.saved', { path: m.path ?? '' }))
    }
  }, [toast])

  const started = useCallback((id: string, m: Mine) => {
    mine.set(id, m)
    const x = early.get(id)
    if (x) { early.delete(id); report(x, m) }
  }, [report])

  /** Upload these files or folders of this computer into dir; answers the transfer's id. */
  const uploadPaths = useCallback(async (dir: string, paths: string[]): Promise<string | null> => {
    if (!paths.length) return null
    try {
      const id = await uploadInto({ cluster, dir }, paths)
      if (id === '') toast(t('code.files.taken.skippedAll'))
      if (!id) return null
      started(id, { kind: 'upload' })
      toast(t('code.files.local.uploading', { what: paths.length === 1 ? base(paths[0]) : tn('code.files.items', paths.length) }))
      return id
    } catch (e) {
      toast(t('code.files.ops.couldNotUpload', { error: (e as Error).message }))
      return null
    }
  }, [cluster, started, toast])

  /** Ask for files and upload them into dir; answers the transfer's id. */
  const upload = useCallback(async (dir: string): Promise<string | null> =>
    uploadPaths(dir, await pickFiles(t('code.files.ops.uploadTo', { cluster: clusterName, dir }))), [clusterName, uploadPaths])

  /** Download to a folder you pick, or with open: to Downloads/HPC Hub/<cluster>, then open it. */
  const download = useCallback(async (path: string, open = false) => {
    const name = base(path)
    const dir = open ? await openFolder(cluster) : await pickFolder(t('code.files.local.downloadTo', { name }))
    if (!dir) return
    try {
      const got = await call<{ id: string; path: string }>('files.download',
        { cluster, remote_path: path, local_dir: dir })
      started(got.id, { kind: 'download', path: got.path, open })
      toast(open ? t('code.files.local.downloadingToOpen', { name }) : t('code.files.local.downloading', { name }))
    } catch (e) {
      toast(t('code.files.local.couldNotDownload', { error: (e as Error).message }))
    }
  }, [cluster, started, toast])

  /** Download several to one folder you pick. */
  const downloadAll = useCallback(async (paths: string[]) => {
    const dir = await pickFolder(tn('code.files.local.downloadManyTo', paths.length))
    if (!dir) return
    for (const path of paths) {
      try {
        const got = await call<{ id: string; path: string }>('files.download',
          { cluster, remote_path: path, local_dir: dir })
        started(got.id, { kind: 'download', path: got.path })
      } catch (e) {
        toast(t('code.files.local.couldNotDownloadName', { name: base(path), error: (e as Error).message }))
      }
    }
    toast(tn('code.files.local.downloadingMany', paths.length))
  }, [cluster, started, toast])

  /** For the page's onFinished: true when it was an upload or download (and said so). */
  const finished = useCallback((x: Transfer) => {
    if (!(x.local !== undefined ? x.local : x.title.includes(HERE))) return false
    const m = mine.get(x.id)
    if (m) { mine.delete(x.id); report(x, m) } else early.set(x.id, x)
    return true
  }, [report])

  return { upload, uploadPaths, download, downloadAll, finished }
}
