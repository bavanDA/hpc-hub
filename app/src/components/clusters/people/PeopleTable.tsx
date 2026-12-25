import type { ReactNode } from 'react'

import { t } from '../../../i18n'
import type { Person } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { Spinner } from '../../ui/Spinner'
import { lastText, personState, type Tone } from './people'

// the app's look is black and white: the dot carries the color
const PILL: Record<Tone, string> = { ok: 'bg-ok-bg text-ok', warn: 'bg-warn-bg text-warn', off: 'bg-pill text-dim' }
const DOT: Record<Tone, string> = { ok: 'bg-ok-dot', warn: 'bg-warn-dot', off: 'border-[1.5px] border-dim' }

export type Actions = {
  onSudo: (p: Person, on: boolean) => void
  onLock: (p: Person) => void
  onRemove: (p: Person) => void
}

/** Everyone with an account on the server. Your own row can't be changed here (no Lock or Remove, its sudo box off);
 *  admin false: your account can't use sudo there, so nothing can be. busy: the user name a change runs for.
 *  children: under the rows, in the same box (Add key). */
export function PeopleTable({ people, admin, busy, children, ...act }: { people: Person[]; admin: boolean
  busy: string; children?: ReactNode } & Actions) {
  return (
    <div className="rounded-lg border border-line bg-card">
      <div className="overflow-x-auto"><table className="w-full border-collapse text-sm">
        <thead><tr className="text-left text-xs text-dim">
          <th className="px-3 py-2 font-semibold">{t('clusters.people.colName')}</th>
          <th className="px-3 py-2 font-semibold">{t('clusters.people.colUser')}</th>
          <th className="px-3 py-2 font-semibold">{t('clusters.people.colLast')}</th>
          <th className="px-3 py-2 font-semibold">{t('clusters.people.colState')}</th>
          <th className="px-3 py-2 font-semibold">{t('clusters.people.colSudo')}</th>
          <th><span className="sr-only">{t('clusters.people.colActions')}</span></th>
        </tr></thead>
        <tbody>{people.map((p) => {
          const [state, tone] = personState(p)
          const fixed = p.you || !admin || !!busy  // your own account, or nothing can change now
          const why = p.you ? t('clusters.people.notYou') : undefined
          return (
            <tr key={p.user} className="border-t border-line align-middle">
              <td className="px-3 py-2 font-semibold [overflow-wrap:anywhere]">{p.name || p.user}</td>
              <td className="px-3 py-2 font-mono select-text">{p.user}</td>
              <td className="px-3 py-2 text-dim" title={p.last || undefined}>{lastText(p)}</td>
              <td className="px-3 py-2"><span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-px
                text-xs font-semibold whitespace-nowrap ${PILL[tone]}`}>
                <span className={`size-[7px] shrink-0 rounded-full ${DOT[tone]}`} />{state}</span></td>
              <td className="px-3 py-2">
                <label className="flex items-center gap-1.5 whitespace-nowrap" title={why}>
                  <input type="checkbox" checked={p.sudo} disabled={fixed} className="size-4 accent-accent"
                    aria-label={t('clusters.people.sudoFor', { user: p.user })}
                    onChange={(e) => act.onSudo(p, e.target.checked)} />
                  {p.sudo ? t('common.yes') : t('common.no')}</label>
              </td>
              <td className="px-3 py-2">
                {!p.you && <div className="flex items-center justify-end gap-1.5">
                  {busy === p.user && <Spinner size={14} />}
                  <EButton small disabled={fixed} onClick={() => act.onLock(p)}>
                    {p.locked ? t('clusters.people.unlock') : t('clusters.people.lock')}</EButton>
                  <EButton small disabled={fixed} onClick={() => act.onRemove(p)}>
                    {t('common.remove')}</EButton>
                </div>}
              </td>
            </tr>
          )
        })}</tbody>
      </table></div>
      {children}
    </div>
  )
}
