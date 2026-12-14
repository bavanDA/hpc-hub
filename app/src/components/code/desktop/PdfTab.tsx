import { useEffect, useMemo, useState } from 'react'

import { t } from '../../../i18n'
import { readFile } from '../../pdf/load'
import { ReadablePdf } from '../../pdf/ReadAloud'

/** A PDF open on the Code page, in its tab: the same viewer as the Files page's, with Read aloud. */
export default function PdfTab({ cluster, path }: { cluster: string; path: string }) {
  const [data, setData] = useState<Uint8Array | null>(null)
  const [progress, setProgress] = useState(0)
  const [error, setError] = useState('')
  const [focused, setFocused] = useState(false)
  const source = useMemo(() => ({ cluster, path }), [cluster, path])

  useEffect(() => {
    const ac = new AbortController()
    readFile(cluster, path, (p) => !ac.signal.aborted && setProgress(p), ac.signal)
      .then((d) => !ac.signal.aborted && setData(d))
      .catch((e: Error) => !ac.signal.aborted && setError(e.message))
    return () => ac.abort()
  }, [cluster, path])

  return (
    <div className="h-full min-h-0">
      <ReadablePdf data={data} source={source} zoom="auto" memory={`${cluster}:${path}`} loading={!data && !error}
        progress={progress} focus={focused} onFocus={setFocused}
        message={error ? <p className="text-bad">{t('code.pdfTab.couldNotRead', { error })}</p> : undefined} />
    </div>
  )
}
