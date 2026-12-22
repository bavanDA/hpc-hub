// A file that changed on the cluster while you edited it. A save that finds it asks first: Compare, Use Yale's
// (the cluster's short name), or Save mine. Compare shows both versions as one diff you settle change by change;
// it also compares a draft from earlier with what is open now. What you keep from the diff is what gets saved.
import { Copy } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Diff, type DiffHandle } from '@shared/components/code/Diff'
import { reloadFile, replaceText, saveFile, type OpenFile } from '@shared/components/code/store'
import { copyText } from '@shared/components/terminals/xterm'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { OpenedFile } from '@shared/types/code'
import { BottomSheet, Button, Sheet, useToast } from '../../ui'
import { languageFor } from './util'

type AFile = Pick<OpenFile, 'key' | 'cluster' | 'path' | 'name' | 'text'>

export type Compare =
  | { kind: 'cluster'; file: AFile }                // yours vs the cluster's now
  | { kind: 'draft'; file: AFile; draft: string }   // the open text vs edits kept from earlier

/** How the file is read and saved: the Code tab's open files, or a paper's (papers/PaperConflict.tsx). */
export type Settle = {
  read: () => Promise<OpenedFile>
  // each answers '' when it is done, else what went wrong
  theirs: () => Promise<string>
  mine: () => Promise<string>
  merged: (text: string, theirs: OpenedFile) => Promise<string>
}

function openFileSettle(f: AFile): Settle {
  const mine = async () => {
    const r = await saveFile(f.key, true)
    return r.saved ? '' : r.conflict ? t('phone.code.conflict.changedAgain') : r.error
  }
  return {
    read: () => call<OpenedFile>('code.open', { cluster: f.cluster, path: f.path }),
    theirs: () => reloadFile(f.key, false).then(() => ''),  // a file it couldn't read says so in its tab
    mine,
    merged: (text) => { replaceText(f.key, text); return mine() },
  }
}

type Props = { compare: Compare; clusterName: string; settle?: Settle; onDone: (msg?: string) => void }

/** A save found a newer file on the cluster: what to do about it. The dimmed part and Back keep editing. */
export function ConflictChoice({ file, clusterName, settle = openFileSettle(file), onCompare, onDone }:
  { file: AFile; clusterName: string; settle?: Settle; onCompare: () => void; onDone: (msg?: string) => void }) {
  const [problem, setProblem] = useState('')
  async function saveMine() {
    const wrong = await settle.mine()
    if (wrong) setProblem(wrong)
    else onDone(t('phone.code.saved'))
  }
  return (
    <BottomSheet onClose={() => onDone()}>
      <h2 className="text-lg font-semibold">{t('phone.code.conflict.title', { name: file.name, cluster: clusterName })}</h2>
      {problem && <p className="pt-1 text-bad">{problem}</p>}
      <div className="mt-5 flex flex-col gap-3">
        <Button kind="primary" onClick={onCompare}>{t('phone.code.conflict.compare')}</Button>
        <Button onClick={() => void settle.theirs()
          .then((wrong) => wrong ? setProblem(wrong) : onDone(t('phone.code.conflict.using', { cluster: clusterName })))}>
          {t('phone.code.conflict.useTheirs', { cluster: clusterName })}</Button>
        <Button onClick={() => void saveMine()}>{t('phone.code.conflict.saveMine')}</Button>
      </div>
    </BottomSheet>
  )
}

export function ConflictSheet({ compare, clusterName, settle, onDone }: Props) {
  const toast = useToast()
  const f = compare.file
  const how = useRef(settle ?? openFileSettle(f)).current
  const [opened, setOpened] = useState<OpenedFile | null>(null)
  const theirs = compare.kind === 'draft' ? f.text : opened?.text ?? null
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const handle = useRef<DiffHandle | null>(null)
  const ext = useMemo(() => languageFor(f.path), [f.path])

  useEffect(() => {
    if (compare.kind !== 'cluster') return
    how.read().then(setOpened).catch((e: Error) => setProblem(e.message))
  }, [compare.kind, how])

  const mine = compare.kind === 'draft' ? compare.draft : f.text
  const result = () => handle.current?.text() ?? mine

  async function keep() {
    if (!opened) return
    setBusy(true)
    const wrong = await how.merged(result(), opened)
    setBusy(false)
    if (wrong) setProblem(wrong)
    else onDone(t('phone.code.saved'))
  }

  async function useTheirs() {
    const wrong = await how.theirs()
    if (wrong) return setProblem(wrong)
    onDone(t('phone.code.conflict.using', { cluster: clusterName }))
  }

  return (
    <Sheet title={compare.kind === 'draft' ? t('phone.code.conflict.earlierEdits')
      : t('phone.code.conflict.compareTitle', { name: f.name })} onClose={() => onDone()}
      actions={compare.kind === 'draft'
        ? <>
            <Button className="flex-1" onClick={() => onDone()}>{t('phone.code.conflict.notNow')}</Button>
            <Button kind="primary" className="flex-1" disabled={theirs === null}
              onClick={() => { replaceText(f.key, result()); onDone(t('phone.code.conflict.inEditor')) }}>
              {t('phone.code.conflict.putInEditor')}</Button>
          </>
        : <>
            <Button className="flex-1" disabled={busy} onClick={() => void useTheirs()}>
              {t('phone.code.conflict.useTheirs', { cluster: clusterName })}</Button>
            <Button kind="primary" className="flex-1" disabled={busy || theirs === null} onClick={() => void keep()}>
              {t('phone.code.conflict.saveMine')}</Button>
          </>}>
      {compare.kind === 'draft' && <p className="mb-3 text-sm text-dim">{t('phone.code.conflict.rejectHint')}</p>}
      {problem && <p className="mb-3 text-sm text-bad">{problem}</p>}
      {theirs === null && !problem && <p className="text-sm text-dim">
        {t('phone.code.conflict.getting', { cluster: clusterName })}</p>}
      {theirs !== null && (
        <Diff original={theirs} proposed={mine} extensions={ext} handle={handle} className="rounded-[10px]" />
      )}
      {compare.kind === 'cluster' && (
        <Button icon={Copy} className="mt-4"
          onClick={() => void copyText(mine)
            .then((ok) => toast(ok ? t('phone.code.conflict.mineCopied') : t('phone.code.couldNotCopy')))}>
          {t('phone.code.conflict.copyMine')}</Button>
      )}
    </Sheet>
  )
}
