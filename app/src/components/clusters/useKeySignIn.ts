import { invoke } from '@tauri-apps/api/core'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { Cluster, KeyTest, MyKey } from '../../types/clusters'
import { copyText } from '../app/clipboard'
import { openSystem } from '../app/openLink'
import { inTauri } from '../app/platform'
import { noted } from '../report/recent'
import { pickKeyFile } from './pickKeyFile'

/** signedIn: the cluster is connected now, so the key works and the test step starts done. */
export type PanelProps = { cluster: Cluster; user: string; onUser: (u: string) => void; onTested?: (ok: boolean) => void
  signedIn?: boolean }

/** The cluster's key page: in a window of HPC Hub's own through the local proxy when HPC Hub's VPN carries it, else
 * in your browser. A failure is said (fail), never a silent switch to the browser: with HPC Hub's VPN the browser
 * can't reach the page either (review of PR #17). */
export async function openKeyPage(c: Cluster, fail: (why: string) => void): Promise<void> {
  if (!inTauri) { await openSystem(c.key_page!); return }
  try {
    const { url, proxy } = await call<{ url: string; proxy: string }>('keys.page_open', { cluster: c.id })
    if (proxy) await invoke('open_key_page', { url: url || c.key_page!, proxyUrl: proxy, title: c.name })
    else await openSystem(url || c.key_page!)
  } catch (e) {
    fail(t('clusters.keyPanel.pageNotOpened', { error: e instanceof Error ? e.message : String(e) }))
  }
}

/** The key's state and what you can do with it. */
export function useKeySignIn({ cluster: c, user, onTested }: PanelProps) {
  const [key, setKey] = useState<MyKey | null | undefined>(undefined)
  const [how, setHow] = useState<'found' | 'made' | 'picked'>('found')
  const [added, setAdded] = useState(false)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const [test, setTest] = useState<KeyTest | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    call<MyKey | null>('keys.mine', { cluster: c.id }).then((k) => {
      setKey(k)
      if (k && user.trim()) setAdded(true)  // a key and a username from before: set up already, start at the test
    }).catch(() => setKey(null))
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (what: () => Promise<void>) => {
    setError('')
    try { await what() } catch (e) { setError((e as Error).message) }
  }
  return {
    key, how, added, copied, busy, test, error,
    setAdded, clearTest: () => { setTest(null); onTested?.(false) },
    /** You said the key is on the key page (I pasted it, I already added this key). Yale takes up to 10 minutes to
     *  pick it up: the backend notes when, so a Connect refused meanwhile says to wait (connect/key_added.py). */
    saidAdded: () => {
      setAdded(true)
      call('keys.added', { cluster: c.id }).catch(noted('Could not note that the key was added'))
    },
    make: () => run(async () => {
      setBusy(true)
      try { setKey(await call<MyKey>('keys.create')); setHow('made') } finally { setBusy(false) }
    }),
    pick: () => run(async () => {
      const path = await pickKeyFile()
      if (!path) return
      setKey(await call<MyKey>('keys.use', { cluster: c.id, path }))
      setHow('picked')
      setTest(null)
      onTested?.(false)
    }),
    copyKey: () => run(async () => {
      await copyText(key!.public)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    }),
    openPage: () => { setError(''); void openKeyPage(c, setError) },
    check: () => run(async () => {
      setBusy(true)
      setTest(null)
      try {
        const got = await call<KeyTest>('keys.test', { cluster: c.id, username: user })
        setTest(got)
        onTested?.(got.ok)
      } finally { setBusy(false) }
    }),
  }
}
