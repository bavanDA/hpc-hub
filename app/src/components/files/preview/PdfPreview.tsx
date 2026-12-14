import { ImageOff } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../../i18n'
import { Pdf } from '../../pdf'
import { readFile } from '../../pdf/load'
import { Note } from './Note'

export function PdfPreview({ cluster, path, stamp }: { cluster: string; path: string; stamp: string }) {
  const [got, setGot] = useState<{ stamp: string; data?: Uint8Array; error?: string } | null>(null)
  const [progress, setProgress] = useState(0)
  useEffect(() => {
    const ac = new AbortController()  // you may pick another file before this one arrives
    setProgress(0)
    readFile(cluster, path, (p) => !ac.signal.aborted && setProgress(p), ac.signal)
      .then((data) => !ac.signal.aborted && setGot({ stamp, data }))
      .catch((e: Error) => !ac.signal.aborted && setGot({ stamp, error: e.message }))
    return () => ac.abort()
  }, [cluster, path, stamp])
  const now = got?.stamp === stamp ? got : null
  return <Pdf compact data={now?.data ?? null} memory={`preview:${stamp}`} loading={!now} progress={progress}
    message={now?.error ? <Note icon={ImageOff} title={t('code.files.preview.none')} text={now.error} /> : undefined} />
}
