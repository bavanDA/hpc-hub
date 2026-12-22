import { useRef } from 'react'

import { t } from '../../i18n'
import type { Clip, Entry, Transfer } from '../../types/files'
import { useToast } from '../useToast'
import { join } from './format'
import { useLocalFiles } from './local'
import { memory } from './memory'
import { finishedMessage, startedMessage } from './messages'
import type { How } from './PasteDialog'
import { copyInto } from './taken'
import { useTransfers } from './useTransfers'

/** Copies in and out of the folder: uploads, downloads and pastes, refreshing it when one lands here. */
export function useCopies({ cluster, here, path, connected, refresh }: {
  cluster: string; here: string; path: string; connected: boolean; refresh: () => void
}) {
  const toast = useToast()
  const dests = useRef(new Map<string, { cluster: string; dir: string }>())
  const local = useLocalFiles(cluster, here)

  const upload = () => {
    if (!connected || !path) return
    const into = { cluster, dir: path }
    local.upload(path).then((id) => id && dests.current.set(id, into))
  }
  /** Files of this computer (pasted or dropped) into the open folder. */
  const uploadPaths = (paths: string[]) => {
    if (!connected || !path) return
    const into = { cluster, dir: path }
    local.uploadPaths(path, paths).then((id) => id && dests.current.set(id, into))
  }
  const download = (es: Entry[]) => (es.length === 1 ? local.download(join(path, es[0].name))
    : local.downloadAll(es.map((e) => join(path, e.name))))

  const transfers = useTransfers((x: Transfer) => {
    if (!local.finished(x)) toast(finishedMessage(x))
    const d = dests.current.get(x.id)
    if (!x.error && d && d.cluster === memory.cluster && d.dir === memory.paths[d.cluster]) refresh()
  })

  /** False when the question about a taken name was closed: nothing was copied. */
  const start = (clips: Clip[], skip: string[], how: How, total: number) => {
    const into = { cluster, dir: path }
    return copyInto(into, clips, { skip, how, total }, {
      started: (id, c) => { dests.current.set(id, into); toast(startedMessage(c.cluster === cluster, how, c.name)) },
      failed: (e) => toast(t('code.files.ops.couldNotStart', { error: e.message })),
      none: toast,
    })
  }

  return { local, upload, uploadPaths, download, transfers, start }
}
