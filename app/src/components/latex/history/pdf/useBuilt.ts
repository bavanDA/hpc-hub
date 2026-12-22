import { useCallback, useEffect, useRef, useState } from 'react'

import { useEvent } from '../../../../hooks'
import type { PdfJob } from '../../../../types/history'
import { readFile } from '../../../pdf/load'
import { git, type Where } from '../git'

/** note: what to say beside the PDF (files that were left out of it), or '' */
type BuildState = { data: Uint8Array | null; error: string; note: string; seconds: number; cached: boolean; started: number }
const EMPTY: BuildState = { data: null, error: '', note: '', seconds: 0, cached: false, started: 0 }

export function useBuilt(where: Where, main: string, version: string, against: string | null, guard: (run: () => void) => void,
  skip = false) {
  const [st, setSt] = useState<BuildState>(EMPTY)
  const [job, setJob] = useState('')
  const guardNow = useRef(guard)
  guardNow.current = guard
  const load = useCallback((path: string, seconds: number, cached: boolean, note = '') => {
    readFile(where.cluster, path).then((data) => setSt({ data, error: '', note, seconds, cached, started: 0 }))
      .catch((e: Error) => setSt((s) => ({ ...s, error: e.message, started: 0 })))
  }, [where])
  const start = useCallback(() => {
    setSt(EMPTY)
    const go = () => {
      setSt((s) => ({ ...s, started: Date.now() }))
      git<{ path?: string; id?: string; note?: string }>('pdf', where, { main, version, against })
        .then((r) => r.path ? load(r.path, 0, true, r.note) : setJob(r.id ?? ''))
        .catch((e: Error) => setSt((s) => ({ ...s, error: e.message, started: 0 })))
    }
    guardNow.current(go)
  }, [where, main, version, against, load])
  useEffect(() => { if (!skip) start() }, [skip, start])
  useEvent<PdfJob>('latex-git-pdf', (e) => {
    if (e.id !== job) return
    setJob('')
    if (e.ok) load(e.path, e.seconds, false, e.note)
    else setSt((s) => ({ ...s, error: e.error, started: 0 }))
  })
  return { ...st, retry: start }
}
