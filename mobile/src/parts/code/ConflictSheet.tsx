// A file that changed on the cluster while you edited it. A save that finds it asks first: Compare, Use Yale's
// (the cluster's short name), or Save mine. Compare shows both versions as one diff you settle change by change;
// it also compares a draft from earlier with what is open now. What you keep from the diff is what gets saved.
import { Copy } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { combine } from '@shared/components/code/combine'
import { Diff, type DiffHandle } from '@shared/components/code/Diff'
import { putMerged, reloadFile, replaceText, saveFile, type OpenFile } from '@shared/components/code/store'
import { copyText } from '@shared/components/terminals/xterm'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import type { OpenedFile } from '@shared/types/code'
import { BottomSheet, Button, ConfirmDialog, Sheet, useToast } from '../../ui'
import { languageFor } from './util'

type AFile = Pick<OpenFile, 'key' | 'cluster' | 'path' | 'name' | 'text' | 'saved'>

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

/** sha: the version on the cluster the question is about ('' when the file is gone there). */
function openFileSettle(f: AFile, sha: string): Settle {
  let seen = sha
  const save = async (over?: string) => {
    const r = await saveFile(f.key, over)
    if (!r.saved && r.conflict) seen = r.sha
    return r.saved ? '' : r.conflict ? t('phone.code.conflict.changedAgain') : r.error
  }
  return {
    read: () => call<OpenedFile>('code.open', { cluster: f.cluster, path: f.path }),
    theirs: () => reloadFile(f.key).then(() => ''),  // a file it couldn't read says so in its tab
    mine: () => save(seen),
    merged: (text, theirs) => { putMerged(f.key, text, theirs); return save() },
  }
}

/** Asks before your edits are thrown away for the cluster's version. */
function TheirsQuestion({ clusterName, onTheirs, onClose }:
  { clusterName: string; onTheirs: () => void; onClose: () => void }) {
  return <ConfirmDialog title={t('phone.code.confirm.theirsTitle', { cluster: clusterName })} danger
    text={t('phone.code.confirm.theirsText', { cluster: clusterName })} keep={t('phone.code.confirm.keep')}
    confirm={t('phone.code.conflict.useTheirs', { cluster: clusterName })} onConfirm={onTheirs} onClose={onClose} />
}

type Props = { compare: Compare; clusterName: string; settle?: Settle; onDone: (msg?: string) => void }

/** A save found a newer file on the cluster: what to do about it. The dimmed part and Back keep editing. */
export function ConflictChoice({ file, clusterName, gone, sha = '', discard = false, settle, onCompare, onDone }: {
  file: AFile; clusterName: string; gone: boolean; sha?: string; discard?: boolean; settle?: Settle
  onCompare: () => void; onDone: (msg?: string) => void }) {
  const how = useRef(settle ?? openFileSettle(file, sha)).current
  const [problem, setProblem] = useState('')
  const [asking, setAsking] = useState(discard)  // discard: only that question, no save found another version
  async function saveMine() {
    const wrong = await how.mine()
    if (wrong) setProblem(wrong)
    else onDone(t('phone.code.saved'))
  }
  const useTheirs = () => void how.theirs()
    .then((wrong) => wrong ? setProblem(wrong) : onDone(t('phone.code.conflict.using', { cluster: clusterName })))
  if (asking) return <TheirsQuestion clusterName={clusterName} onTheirs={useTheirs}
    onClose={() => discard ? onDone() : setAsking(false)} />
  return (
    <BottomSheet onClose={() => onDone()}>
      <h2 className="text-lg font-semibold">{gone ? t('code.save.goneFrom', { name: file.name, cluster: clusterName })
        : t('phone.code.conflict.title', { name: file.name, cluster: clusterName })}</h2>
      {gone && <p className="pt-1 text-dim">{t('code.save.goneNote')}</p>}
      {problem && <p className="pt-1 text-bad">{problem}</p>}
      <div className="mt-5 flex flex-col gap-3">
        {!gone && <>
          <Button kind="primary" onClick={onCompare}>{t('phone.code.conflict.compare')}</Button>
          <Button onClick={() => setAsking(true)}>
            {t('phone.code.conflict.useTheirs', { cluster: clusterName })}</Button>
        </>}
        <Button onClick={() => void saveMine()}>{t('phone.code.conflict.saveMine')}</Button>
      </div>
    </BottomSheet>
  )
}

export function ConflictSheet({ compare, clusterName, settle, onDone }: Props) {
  const toast = useToast()
  const f = compare.file
  const how = useRef(settle ?? openFileSettle(f, '')).current
  const [opened, setOpened] = useState<OpenedFile | null>(null)
  const [yours, setYours] = useState({ from: f.saved, text: f.text })
  const theirs = compare.kind === 'draft' ? f.text : opened?.text ?? null
  const [problem, setProblem] = useState('')
  const [busy, setBusy] = useState(false)
  const [asking, setAsking] = useState(false)
  const handle = useRef<DiffHandle | null>(null)
  const ext = useMemo(() => languageFor(f.path), [f.path])

  useEffect(() => {
    if (compare.kind !== 'cluster') return
    how.read().then(setOpened).catch((e: Error) => setProblem(e.message))
  }, [compare.kind, how])

  const mine = compare.kind === 'draft' ? compare.draft
    : opened ? combine(yours.from, yours.text, opened.text) : f.text
  const result = () => handle.current?.text() ?? mine

  async function keep() {
    if (!opened) return
    setBusy(true)
    const text = result()
    const wrong = await how.merged(text, opened)
    if (wrong) {  // it may have changed once more: what you picked goes on top of the version there now
      setProblem(wrong)
      setYours({ from: opened.text, text })
      await how.read().then(setOpened).catch((e: Error) => setProblem(e.message))
    }
    setBusy(false)
    if (!wrong) onDone(t('phone.code.saved'))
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
            <Button className="flex-1" disabled={busy} onClick={() => setAsking(true)}>
              {t('phone.code.conflict.useTheirs', { cluster: clusterName })}</Button>
            <Button kind="primary" className="flex-1" disabled={busy || theirs === null} onClick={() => void keep()}>
              {t('code.save.useThisAndSave')}</Button>
          </>}>
      <p className="mb-3 text-sm text-dim">{compare.kind === 'draft' ? t('phone.code.conflict.rejectHint')
        : t('code.save.compareNote')}</p>
      {problem && <p className="mb-3 text-sm text-bad">{problem}</p>}
      {theirs === null && !problem && <p className="text-sm text-dim">
        {t('phone.code.conflict.getting', { cluster: clusterName })}</p>}
      {theirs !== null && (
        <Diff original={theirs} proposed={mine} extensions={ext} handle={handle} className="rounded-[10px]" />
      )}
      {compare.kind === 'cluster' && (
        <Button icon={Copy} className="mt-4"
          onClick={() => void copyText(f.text)
            .then((ok) => toast(ok ? t('phone.code.conflict.mineCopied') : t('phone.code.couldNotCopy')))}>
          {t('phone.code.conflict.copyMine')}</Button>
      )}
      {asking && <TheirsQuestion clusterName={clusterName} onTheirs={() => void useTheirs()} onClose={() => setAsking(false)} />}
    </Sheet>
  )
}
