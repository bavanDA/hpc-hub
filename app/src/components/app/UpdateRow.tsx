// Settings' Check for updates row: the version you have, a Check now button that asks GitHub now (the app's own
// update check, updates.ts) and says what it found, and Update when there is one, which opens the update window.
// The Microsoft Store build: the version you have and where updates come from, no button (storeBuild.ts).
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { EButton } from '../e/EButton'
import { Row } from '../e/Row'
import { noted } from '../report/recent'
import { useStoreBuild } from './storeBuild'
import { checkUpdates, openUpdateDialog, useUpdateState } from './updates'
import { updateLine } from './updateLine'

export function UpdateRow({ onOpen }: { onOpen: () => void }) {
  const s = useUpdateState()
  const [version, setVersion] = useState('')
  useEffect(() => {
    call<{ version: string; fix?: number | null }>('app.version')
      .then((v) => setVersion(v.fix ? t('app.about.versionFix', { version: v.version, fix: v.fix }) : v.version))
      .catch(noted('Could not read the app version'))
  }, [])
  const store = useStoreBuild()
  if (store) return <Row label={t('app.update.fromStore')}
    sub={version ? t('app.settings.youHave', { version }) : undefined} />
  const line = updateLine(s, version)
  return (
    <Row label={t('app.update.check')} sub={line.sub}>
      {line.action === 'update'
        ? <EButton small kind="primary" onClick={() => { onOpen(); openUpdateDialog() }}>{t('app.update.update')}</EButton>
        : <EButton small disabled={line.action === 'busy'} onClick={() => void checkUpdates()}>
          {t('app.settings.checkNow')}</EButton>}
    </Row>
  )
}
