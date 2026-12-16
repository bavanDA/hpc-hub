// Settings' Servers row: one line and the Add a server button (what it does: addServer.ts).
import { Plus } from 'lucide-react'

import { t } from '../../i18n'
import { EButton } from '../e/EButton'
import { Row } from '../e/Row'

export function AddServerRow({ onOpen }: { onOpen: () => void }) {
  return (
    <Row label={t('app.settings.serversNote')}>
      <EButton small icon={Plus} onClick={onOpen}>{t('clusters.addServer.open')}</EButton>
    </Row>
  )
}
