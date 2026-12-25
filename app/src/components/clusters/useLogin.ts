import { useEffect, useRef, useState } from 'react'

import { call } from '../../rpc'
import type { Logins } from '../../types/clusters'

export type Login = ReturnType<typeof useLogin>

/** The cluster's login as you type it, starting from the saved one. */
export function useLogin(cluster: string) {
  const [saved, setSaved] = useState<Logins | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState('')
  const [user, setUserNow] = useState('')
  const typed = useRef(false)  // you typed a name before the saved one came: yours stays (it lost its first letters)
  const setUser = (name: string) => { typed.current = true; setUserNow(name) }
  const [password, setPassword] = useState('')
  const [usePassword, setUsePassword] = useState(false)  // a key cluster that takes a password too
  useEffect(() => {
    typed.current = false
    let current = true  // a late answer for a cluster shown before is not this one's
    call<Logins>('clusters.login', { cluster }).then((l) => {
      if (!current) return
      setSaved(l)
      if (!typed.current) setUserNow(l.ssh.username)
    }).catch((e: Error) => { if (current) setFailed(e.message) }).finally(() => { if (current) setLoaded(true) })
    return () => { current = false }
  }, [cluster])
  const changed = !!password || (!!saved && user !== saved.ssh.username)
  /** A password typed is saved in the keyring; remember false keeps it until HPC Hub quits (logins.py set_login). */
  const save = (remember = true) => call('clusters.set_login', { cluster, kind: 'ssh', username: user, password, remember })
  return { saved, setSaved, loaded, failed, user, setUser, password, setPassword, usePassword, setUsePassword, changed,
    save }
}
