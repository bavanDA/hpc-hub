// The Code tab's questions when the open file changed on the cluster, for a paper: Compare, theirs, or Save mine.
import { useState } from 'react'

import { basename } from '@shared/components/latex/bits'
import type { Conflict, Docs } from '@shared/components/latex/openDoc'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { OpenedFile } from '@shared/types/code'
import { useToast } from '../../ui'
import { ConflictChoice, ConflictSheet, type Settle } from '../code/ConflictSheet'

export function PaperConflict({ cluster, clusterName, conflict, docs }:
  { cluster: string; clusterName: string; conflict: Conflict; docs: Docs }) {
  const toast = useToast()
  const [comparing, setComparing] = useState(false)
  const { path } = conflict
  const file = { key: `${cluster}:${path}`, cluster, path, name: basename(path), text: docs.text(), saved: docs.from() }
  // another version once more: the question comes back by itself
  const saved = (ok: boolean) => ok ? '' : t('phone.code.conflict.changedAgain')
  const settle: Settle = {
    read: async () => {
      const r = await call<OpenedFile>('latex.read', { cluster, path })
      if (!r.writable) throw new Error(r.readonly_reason)
      return r
    },
    theirs: docs.theirs,
    mine: () => docs.mine().then(saved),
    merged: (text, r) => docs.merged(text, r).then(saved),
  }
  const done = (msg?: string) => { docs.keepEditing(); if (msg) toast(msg) }
  return comparing
    ? <ConflictSheet compare={{ kind: 'cluster', file }} clusterName={clusterName} settle={settle} onDone={done} />
    : <ConflictChoice file={file} clusterName={clusterName} gone={!conflict.sha} settle={settle}
        discard={conflict.discard}
        onCompare={() => setComparing(true)} onDone={done} />
}
