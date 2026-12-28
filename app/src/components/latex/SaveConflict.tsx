import { useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import type { OpenedFile } from '../../types/code'
import { combine } from '../code/combine'
import { CompareDialog } from '../code/desktop/Compare'
import { ConflictDialog, TheirsDialog } from '../code/desktop/Conflict'
import { useToast } from '../useToast'
import { basename } from './bits'
import type { Conflict, Docs } from './openDoc'

/** The Code page's questions when the open file changed on the cluster, for a paper. */
export function SaveConflict({ cluster, clusterName, conflict, docs }:
  { cluster: string; clusterName: string; conflict: Conflict; docs: Docs }) {
  const toast = useToast()
  const [step, setStep] = useState<'ask' | 'theirs' | OpenedFile>(conflict.discard ? 'theirs' : 'ask')
  const name = basename(conflict.path)
  const compare = () => call<OpenedFile>('latex.read', { cluster, path: conflict.path })
    .then((r) => {
      if (r.writable) setStep(r)
      else toast(t('code.save.couldNotRead', { name, error: r.readonly_reason }))
    })
    .catch((e: Error) => toast(t('code.save.couldNotRead', { name, error: e.message })))
  if (step === 'ask') {
    return <ConflictDialog name={name} cluster={clusterName} gone={!conflict.sha} onCompare={() => void compare()}
      onTheirs={() => setStep('theirs')} onMine={() => void docs.mine()} onClose={docs.keepEditing} />
  }
  if (step === 'theirs') {
    return <TheirsDialog name={name} cluster={clusterName} onClose={docs.keepEditing}
      onTheirs={() => { docs.keepEditing(); void docs.theirs() }} />
  }
  return <CompareDialog title={t('code.save.compareTitle', { name })} path={conflict.path} base={step.text}
    mine={combine(docs.from(), docs.text(), step.text)} note={t('code.save.compareNote')} useLabel={t('code.save.useThisAndSave')}
    onClose={docs.keepEditing} onUse={(text) => void docs.merged(text, step)} />
}
