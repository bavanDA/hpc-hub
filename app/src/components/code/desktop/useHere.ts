import { useCallback, useRef } from 'react'

import { useEvent } from '../../../hooks'
import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { Transfer } from '../../../types/files'
import { inTauri } from '../../app/platform'
import { openFolder, openPage } from '../../files/local'
import { fileOf, savedMessage } from '../../latex/pdfDownload'
import { useToast } from '../../useToast'

/** A cluster file on this computer. Download: into Downloads/HPC Hub/<cluster> under its own name (a free one when
 *  taken), with Show in folder. Open in browser: the page and the files it uses from its folder come to
 *  Downloads/HPC Hub/<cluster>/pages, fresh each time, and open in the default browser. */
export function useHere() {
  const toast = useToast()
  const ours = useRef(new Map<string, string>())  // transfer id: where it lands
  const early = useRef(new Map<string, Transfer>())  // ended before files.download answered with its id
  const asking = useRef(0)

  const report = useCallback((x: Transfer, path: string) => {
    if (x.error) {
      toast(x.cancelled ? t('code.here.cancelled')
        : t('code.here.couldNotDownload', { file: fileOf(path), error: x.error }))
      return
    }
    toast(savedMessage(path), {
      action: { label: t('code.here.showInFolder'),
        run: () => { call('files.show_here', { path }).catch((e: Error) => toast(t('code.here.couldNotShow', { error: e.message }))) },
      } })
  }, [toast])

  useEvent<Transfer>('transfer', (x) => {
    if (!x.finished) return
    const path = ours.current.get(x.id)
    if (path !== undefined) { ours.current.delete(x.id); report(x, path) }
    else if (asking.current > 0) early.current.set(x.id, x)
  })

  const download = useCallback(async (cluster: string, path: string) => {
    asking.current++
    try {
      const got = await call<{ id: string; path: string }>('files.download',
        { cluster, remote_path: path, local_dir: await openFolder(cluster) })
      const x = early.current.get(got.id)
      if (x) report(x, got.path)
      else { ours.current.set(got.id, got.path); toast(t('code.here.downloading', { file: fileOf(got.path) })) }
    } catch (e) {
      toast(t('code.here.couldNotDownload', { file: fileOf(path), error: (e as Error).message }))
    } finally {
      if (--asking.current === 0) early.current.clear()
    }
  }, [report, toast])

  const browse = useCallback(async (cluster: string, path: string) => {
    toast(t('code.here.opening', { file: fileOf(path) }))
    try {
      const here = await call<string>('terminals.page', { cluster, path })
      if (inTauri) await openPage(here)
      else toast(savedMessage(here))
    } catch (e) {
      toast(t('code.here.couldNotOpen', { file: fileOf(path), error: (e as Error).message ?? String(e) }))
    }
  }, [toast])

  return { download, browse }
}
