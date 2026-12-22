// Files between the cluster and this phone. Upload: Android's picker copies the files into the app's cache, then
// files.upload sends them. Download: files.download into the cache, then, once the copy is done, into
// Downloads/HPC Hub, or opened or shared from there. Progress shows with the other copies (`transfer` events);
// the finish is watched here, outside React, so leaving the Files screen doesn't lose it.
import { uploadInto } from '@shared/components/files/taken'
import { t, tn } from '@shared/i18n'
import { call, on } from '@shared/rpc'
import type { Transfer } from '@shared/types/files'
import { openWith, pickFiles, saveToDownloads, share } from '../native'

type Then = 'save' | 'open' | 'share'

const CACHE = '~/.cache/hpc-hub/downloads'  // the backend's home is the app's private folder
const waiting = new Map<string, { path: string; name: string; then: Then }>()
const early = new Map<string, Transfer>()  // finished before files.download answered with its id
let notify: (text: string) => void = () => {}

/** The screen that shows messages for uploads and downloads (the last one mounted). */
export const setLocalNotify = (fn: (text: string) => void) => { notify = fn }

const failed = (e: unknown) => String((e as Error)?.message ?? e)

async function landed(x: Transfer, w: { path: string; name: string; then: Then }) {
  if (x.error) {
    notify(x.cancelled ? t('phone.files.local.cancelled') : t('phone.files.local.failed', { error: x.error }))
    return
  }
  try {
    if (w.then === 'share') await share({ path: w.path, title: w.name })
    else if (w.then === 'open') await openWith(w.path)
    else {
      const { place } = await saveToDownloads(w.path, w.name)
      notify(x.note || t('phone.files.local.saved', { name: w.name, folder: place }))
    }
  } catch (e) {
    notify(failed(e))
  }
}

const stop = on('transfer', (d) => {
  const x = d as Transfer
  if (!x.finished) return
  const w = waiting.get(x.id)
  if (w) { waiting.delete(x.id); landed(x, w) } else early.set(x.id, x)
})
import.meta.hot?.dispose(stop)

/** Copy a file or folder to this phone, then save it in Downloads, open it, or share it; as: the name it gets
 *  (a paper's PDF comes as thesis.pdf). */
export async function download(cluster: string, path: string, then: Then = 'save', as = '') {
  const name = as || path.replace(/\/+$/, '').split('/').pop() || path
  try {
    const got = await call<{ id: string; path: string }>('files.download',
      { cluster, remote_path: path, local_dir: CACHE, name: as })
    const w = { path: got.path, name, then }
    const x = early.get(got.id)
    if (x) { early.delete(got.id); landed(x, w) } else waiting.set(got.id, w)
    notify(then === 'save' ? t('phone.files.local.downloading', { name }) : t('phone.files.local.getting', { name }))
  } catch (e) {
    notify(t('phone.files.local.couldNotDownload', { name, error: failed(e) }))
  }
}

/** Pick files on this phone and upload them into dir. */
export async function upload(cluster: string, dir: string) {
  try {
    const picked = await pickFiles({ multiple: true })
    if (!picked.length) return
    const id = await uploadInto({ cluster, dir }, picked.map((p) => p.path))
    if (id === '') notify(t('code.files.taken.skippedAll'))
    if (!id) return
    notify(picked.length === 1 ? t('phone.files.local.uploading', { name: picked[0].name })
      : tn('phone.files.local.uploadingCount', picked.length))
  } catch (e) {
    notify(failed(e))
  }
}
