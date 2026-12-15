import type { ReactNode } from 'react'

import { t, tx } from '../../../i18n'
import { Field } from '../../e/Field'
import { BOX } from '../../e/styles'
import { formCheck, suggestUser } from './people'
import type { Form } from './store'

function Step({ n, children }: { n: number; children: ReactNode }) {
  return (
    <div className="flex items-start gap-2.5 border-t border-line px-3.5 py-2.5 first:border-t-0">
      <span className="grid size-[22px] shrink-0 place-items-center rounded-full bg-pill text-xs font-bold">{n}</span>
      <div className="min-w-0 flex-1 text-sm">{children}</div>
    </div>
  )
}

const Mono = ({ children }: { children: ReactNode }) => <span className="font-mono">{children}</span>

/** Add a person: their name, a user name on the server, their public key (or later), and sudo, off at first. The
 *  user name follows the name ("Kim Park": kpark) until you type one. */
export function AddPerson({ form: f, taken, server, onChange, onSubmit }: {
  form: Form; taken: string[]; server: string; onChange: (change: Partial<Form>) => void; onSubmit: () => void
}) {
  const { problems } = formCheck(f, taken, server)
  const user = f.user.trim() || 'kpark'
  return (
    <form className="flex flex-col gap-4 px-5 pb-2" onSubmit={(e) => { e.preventDefault(); onSubmit() }}>
      <div className="grid grid-cols-[1.4fr_1fr] gap-2.5 max-sm:grid-cols-1">
        <div>
          <Field label={t('clusters.people.name')} value={f.name} autoFocus maxLength={60}
            placeholder={t('clusters.people.namePlaceholder')} aria-invalid={!!problems.name}
            onChange={(e) => onChange({ name: e.target.value,
              ...(f.userTyped ? {} : { user: suggestUser(e.target.value) }) })} />
          {problems.name && <p className="text-sm text-bad">{problems.name}</p>}
        </div>
        <div>
          <Field label={t('clusters.people.user')} value={f.user} placeholder="kpark"
            aria-invalid={!!problems.user}
            onChange={(e) => onChange({ user: e.target.value, userTyped: !!e.target.value })} />
          {problems.user && <p role="alert" className="text-sm text-bad">{problems.user}</p>}
        </div>
      </div>
      <button type="submit" hidden />
      <label className="block">
        <span className="mb-1.5 block text-sm text-dim">{t('clusters.people.key')}</span>
        <textarea value={f.key} spellCheck={false} rows={3} placeholder={t('clusters.people.keyPlaceholderLong')}
          aria-invalid={!!problems.key} onChange={(e) => onChange({ key: e.target.value })}
          className={`${BOX} block resize-y py-2 font-mono text-xs`} />
        {problems.key ? <span className="block pt-1 text-sm text-bad">{problems.key}</span>
          : <span className="block pt-1 text-sm text-dim">{t('clusters.people.keyLater')}</span>}
      </label>
      <label className="flex items-start gap-2.5">
        <input type="checkbox" checked={f.sudo} onChange={(e) => onChange({ sudo: e.target.checked })}
          className="mt-0.5 size-4 shrink-0 accent-accent" />
        <span><span className="block font-semibold">{t('clusters.people.sudo')}</span>
          <span className="block text-sm text-dim">{t('clusters.people.sudoText')}</span></span>
      </label>
      <div className="rounded-lg border border-line bg-card">
        <Step n={1}>{tx('clusters.people.stepAccount', { user: <Mono>{user}</Mono> })}</Step>
        <Step n={2}>{f.key.trim() ? tx('clusters.people.stepKey', { file: <Mono>~{user}/.ssh/authorized_keys</Mono> })
          : t('clusters.people.stepNoKey')}</Step>
      </div>
    </form>
  )
}
