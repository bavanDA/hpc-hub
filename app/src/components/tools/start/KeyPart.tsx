// Claude with an Anthropic API key that stays on this computer: the key, what one tab may use, and who uses it now.
import { useEffect, useState } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { KeyChoice, KeyState } from '../../../types/tools'
import { storeName } from '../../clusters/PasswordStoreInfo'
import { EButton } from '../../e/EButton'
import { Field } from '../../e/Field'
import { Note } from '../../e/Note'
import { NumberRow } from '../../e/NumberRow'
import { Row } from '../../e/Row'
import { ToggleRow } from '../../e/ToggleRow'

const EVERY = 5000  // ms between two looks at what the tabs used

const clock = (s: number) => new Date(s * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })

export function KeyPart({ choice, onChange }: { choice: KeyChoice; onChange: (k: KeyChoice) => void }) {
  const [state, setState] = useState<KeyState | null>(null)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!choice.here) return
    let gone = false
    const read = () => call<KeyState>('agent_keys.state').then((s) => { if (!gone) setState(s) })
      .catch((e: Error) => { if (!gone) setError(t('terminals.start.key.failed', { error: e.message })) })
    void read()
    const timer = setInterval(read, EVERY)
    return () => { gone = true; clearInterval(timer) }
  }, [choice.here])

  const act = (method: string, params: Record<string, unknown> = {}) => {
    setBusy(true)
    setError('')
    call<KeyState>(method, params).then((s) => { setState(s); setTyped('') })
      .catch((e: Error) => setError(e.message)).finally(() => setBusy(false))
  }
  return <KeyView {...{ choice, onChange, state, typed, setTyped, busy, error, act }} />
}

type View = {
  choice: KeyChoice; onChange: (k: KeyChoice) => void; state: KeyState | null
  typed: string; setTyped: (s: string) => void; busy: boolean; error: string
  act: (method: string, params?: Record<string, unknown>) => void
}

export function KeyView({ choice, onChange, state, typed, setTyped, busy, error, act }: View) {
  const store = state ? storeName(state.store) : ''
  return (
    <>
      <ToggleRow label={t('terminals.start.key.title')} sub={t('terminals.start.key.sub')} checked={choice.here}
        onChange={(here) => onChange({ ...choice, here })} />
      {choice.here && state && !state.saved && (
        <form className="border-b border-line px-5 pb-3" onSubmit={(e) => { e.preventDefault(); act('agent_keys.save', { key: typed }) }}>
          <Field label={t('terminals.start.key.field')} type="password" value={typed} placeholder="sk-ant-…"
            onChange={(e) => setTyped(e.target.value)} />
          <p className="pb-2 text-sm text-dim">{t('terminals.start.key.where', { store })}</p>
          <EButton type="submit" disabled={busy || !typed.trim()}>{busy ? t('terminals.start.key.saving') : t('terminals.start.key.save')}</EButton>
        </form>
      )}
      {choice.here && state?.saved && (
        <>
          <Row label={t('terminals.start.key.saved', { store })} sub={t('terminals.start.key.savedSub')}
            value={<EButton disabled={busy} onClick={() => act('agent_keys.forget')}>{t('terminals.start.key.remove')}</EButton>} />
          <NumberRow label={t('terminals.start.key.dollars')} value={choice.dollars} unit={t('terminals.start.key.dollarsUnit')}
            max={500} note={t('terminals.start.key.dollarsNote')} onChange={(dollars) => onChange({ ...choice, dollars })} />
          <NumberRow label={t('terminals.start.key.hours')} value={choice.hours} unit={t('terminals.start.key.hoursUnit')}
            max={72} note={t('terminals.start.key.hoursNote')} onChange={(hours) => onChange({ ...choice, hours })} />
          {state.tabs.length > 0 && <h3 className="px-5 pt-3 text-sm text-dim">{t('terminals.start.key.using')}</h3>}
          {state.tabs.map((x) => (
            <Row key={`${x.cluster} ${x.tab}`} label={x.title}
              sub={x.over ? t('terminals.start.key.usedUp', { dollars: x.dollars })
                : t('terminals.start.key.used', { spent: x.spent.toFixed(2), dollars: x.dollars, when: clock(x.ends) })}
              value={<EButton disabled={busy} onClick={() => act('agent_keys.stop', { cluster: x.cluster, tab: x.tab })}>{t('terminals.start.key.stop')}</EButton>} />
          ))}
        </>
      )}
      {choice.here && error && <div className="pb-3"><Note bad>{error}</Note></div>}
    </>
  )
}
