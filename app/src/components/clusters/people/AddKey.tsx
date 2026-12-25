import { useState } from 'react'

import { t } from '../../../i18n'
import type { Person } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { BOX } from '../../e/styles'
import { firstName, keyProblem } from './people'

/** A person added without a key: the key they send you (Join a server shows it to them) goes in here. */
export function AddKey({ person, disabled, onAdd }: { person: Person; disabled: boolean; onAdd: (key: string) => void }) {
  const [key, setKey] = useState('')
  const problem = keyProblem(key)
  const ready = !!key.trim() && !problem && !disabled
  return (
    <form className="flex items-start gap-3 border-t border-line px-3.5 py-2.5"
      onSubmit={(e) => { e.preventDefault(); if (ready) onAdd(key.trim()) }}>
      <div className="min-w-0 flex-1">
        <div className="font-semibold">{person.name || person.user}</div>
        <div className="text-sm text-dim">{t('clusters.people.keyFor', { first: firstName(person) })}</div>
        <input value={key} spellCheck={false} autoComplete="off" placeholder={t('clusters.people.keyPlaceholder')}
          aria-label={t('clusters.people.keyOf', { user: person.user })} aria-invalid={!!problem}
          onChange={(e) => setKey(e.target.value)} className={`mt-1.5 h-9 font-mono text-sm ${BOX}`} />
        {problem && <p className="pt-1 text-sm text-bad">{problem}</p>}
      </div>
      <EButton small kind="primary" type="submit" disabled={!ready} className="mt-7 h-9">
        {t('clusters.people.addKey')}</EButton>
    </form>
  )
}
