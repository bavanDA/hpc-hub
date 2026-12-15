import { useState } from 'react'

import { t } from '../../../i18n'
import type { Person } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { EDialog } from '../../e/EDialog'

/** "Delete their home folder too": checked, it says which folder goes. */
export function RemoveHome({ person, home, onChange }: {
  person: Pick<Person, 'home'>; home: boolean; onChange: (home: boolean) => void
}) {
  return <>
    <label className="flex items-start gap-2.5">
      <input type="checkbox" checked={home} onChange={(e) => onChange(e.target.checked)}
        className="mt-0.5 size-4 shrink-0 accent-accent" />
      <span><span className="block font-semibold">{t('clusters.people.removeHome')}</span>
        <span className="block text-sm text-dim">{t('clusters.people.removeHomeText')}</span></span>
    </label>
    {home && person.home && <p className="text-sm break-all text-dim">
      {t('clusters.people.removeHomeFolder', { home: person.home })}</p>}
  </>
}

/** Remove asks first; their home folder stays unless you check the box. */
export function RemoveDialog({ person, onRemove, onClose }: {
  person: Person; onRemove: (home: boolean) => void; onClose: () => void
}) {
  const [home, setHome] = useState(false)
  return (
    <EDialog title={t('clusters.people.removeTitle', { user: person.user })} width={440} above onClose={onClose}
      actions={<>
        <EButton autoFocus className="flex-1" onClick={onClose}>{t('common.cancel')}</EButton>
        <EButton kind="danger" className="flex-1" onClick={() => { onClose(); onRemove(home) }}>
          {t('common.remove')}</EButton>
      </>}>
      <div className="flex flex-col gap-4 px-5 pb-2">
        <p className="text-dim">{t('clusters.people.removeText')}</p>
        <RemoveHome person={person} home={home} onChange={setHome} />
      </div>
    </EDialog>
  )
}
