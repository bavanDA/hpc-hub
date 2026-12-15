import { useEffect, useRef, useState } from 'react'

import { call } from '../../rpc'

/** One backend call, rerun when params or tick change; null params: no call. refresh: added to the params of a call
 * the tick alone asked for (the Refresh button), never to one new params or a new visit asked for, and never part
 * of what the answer is kept under: a refresh keeps showing the last answer until the new one is in (review of
 * PR 12: fresh: tick > 0 read the whole cluster again on every visit after one Refresh, and said Loading). */
export function useRemote<T>(method: string, params: Record<string, unknown> | null, tick = 0,
  refresh?: Record<string, unknown>) {
  const key = params ? JSON.stringify(params) : ''
  const more = refresh ? JSON.stringify(refresh) : ''
  const [got, setGot] = useState<{ key: string; tick: number; data: T | null; error: string }>(
    { key: '', tick: 0, data: null, error: '' })
  const last = useRef({ key: '', tick })  // the params and tick of the last run
  useEffect(() => {
    const again = !!key && last.current.key === key && last.current.tick !== tick
    last.current = { key, tick }
    if (!key) return
    let live = true
    call<T>(method, again && more ? { ...JSON.parse(key), ...JSON.parse(more) } : JSON.parse(key))
      .then((data) => live && setGot({ key, tick, data, error: '' }))
      .catch((e: Error) => live && setGot({ key, tick, data: null, error: e.message }))
    return () => { live = false }
  }, [method, key, tick, more])
  const fresh = got.key === key && !!key // a refresh keeps showing the last answer until the new one is in
  const loading = !!key && (!fresh || got.tick !== tick)
  return { data: fresh ? got.data : null, error: fresh ? got.error : '', loading }
}
