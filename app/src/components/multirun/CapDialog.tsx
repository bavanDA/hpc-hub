// The Change cap dialog: shown from the board once a cluster's SU cap is reached.
import { useState } from 'react'

import { t } from '../../i18n'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { BOX } from '../e/styles'
import { Spinner } from '../ui/Spinner'
import { setCap, type RunWhere } from './cap'
import { capText, parseCap } from './picks'

/** where: the run, as the board reads it (multirun.status); cid and name: the capped cluster. */
export function CapDialog({ where, cid, name, cap, onClose, onSaved }: {
  where: RunWhere; cid: string; name: string; cap: number | null
  onClose: () => void; onSaved: () => void }) {
  const [text, setText] = useState(capText(cap))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const got = parseCap(text)
  const save = () => {
    if (got === 'bad') return
    setSaving(true)
    setCap(where, cid, got)
      .then(() => { onSaved(); onClose() })
      .catch((e: Error) => { setError(e.message); setSaving(false) })
  }
  return (
    <EDialog title={t('multirun.board.capTitle', { cluster: name })} width={420} onClose={onClose} actions={<>
      <span className="flex-1" />
      <EButton onClick={onClose}>{t('common.cancel')}</EButton>
      <EButton kind="primary" disabled={got === 'bad' || saving} onClick={save}>
        {saving && <Spinner size={14} />}{t('common.save')}</EButton>
    </>}>
      <form className="grid gap-1.5 px-5 pb-2" onSubmit={(e) => { e.preventDefault(); save() }}>
        <input value={text} autoFocus inputMode="numeric" spellCheck={false} aria-invalid={got === 'bad'}
          aria-label={t('terminals.chat.runClusters.suCap')} placeholder={t('terminals.chat.runClusters.noCap')}
          onChange={(e) => setText(e.target.value)} onFocus={(e) => e.target.select()}
          className={`h-10 text-sm tabular-nums ${BOX} aria-invalid:border-bad`} />
        <span className={`text-sm ${got === 'bad' ? 'text-bad' : 'text-dim'}`}>
          {got === 'bad' ? t('terminals.chat.runClusters.capBad', { cluster: name }) : t('multirun.board.capEmpty')}</span>
        {error && <p className="text-sm text-bad">{error}</p>}
      </form>
    </EDialog>
  )
}
