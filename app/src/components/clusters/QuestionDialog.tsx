import { ShieldCheck } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import type { Cluster, Question } from '../../types/clusters'
import { EButton } from '../e/EButton'
import { EDialog } from '../e/EDialog'
import { Field } from '../e/Field'
import { List } from '../e/List'
import { MainButton } from '../e/MainButton'
import { Row } from '../e/Row'
import { askAnswer } from './askAnswer'
import { TrustKey } from './addServer/TrustKey'
import { AuthenticatorHelp } from './AuthenticatorHelp'
import { ChromeWindowLogin } from './ChromeWindowLogin'
import { RememberPassword } from './PasswordStoreInfo'
import { WebLogin } from './WebLogin'

const digits = (text: string) => text.replace(/\s/g, '')

export function QuestionDialog({ q, cluster, onAnswer }:
  { q: Question; cluster?: Cluster; onAnswer: (answer: string | null) => void }) {
  const [text, setText] = useState('')
  const [help, setHelp] = useState(false)
  const [remember, setRemember] = useState(!!q.remember)  // unchecked at first (logins.py password_for)
  const cancel = () => onAnswer(null)
  const send = () => onAnswer(askAnswer(q, text, remember))

  if (q.kind === 'chrome-window') return <ChromeWindowLogin q={q} onAnswer={onAnswer} />
  if (q.kind === 'web-login') return <WebLogin q={q} onAnswer={onAnswer} />
  if (q.kind === 'confirm' && q.host_key)
    return <TrustKey name={q.name} found={q.host_key} onTrust={() => onAnswer('yes')} onCancel={cancel} />
  if (q.kind === 'confirm') {
    return (
      <EDialog title={q.title ?? q.name} width={440} onClose={cancel} actions={<>
        <EButton onClick={cancel}>{t('clusters.question.notNow')}</EButton>
        <MainButton className="flex-1" autoFocus onClick={() => onAnswer('yes')}>
          {q.yes || t('clusters.question.setUp')}</MainButton>
      </>}>
        <p className="px-5 pb-2 text-dim">{q.prompt}</p>
      </EDialog>
    )
  }

  if (q.kind === 'code') {
    const auto = q.auto !== false  // an authenticator's code is 6 digits: sent as soon as they are in
    const typed = (v: string) => {
      setText(v)
      if (auto && /^\d{6}$/.test(digits(v))) onAnswer(digits(v))
    }
    return (
      <>
        <EDialog title={t('clusters.question.codeTitle', { name: cluster?.name ?? q.name })} width={440} onClose={cancel} actions={<>
          <EButton onClick={cancel}>{t('clusters.signIn.stop')}</EButton>
          <MainButton className="flex-1" disabled={!digits(text)} onClick={() => onAnswer(digits(text))}>
            {t('clusters.question.send')}</MainButton>
        </>}>
          <p className="px-5 pb-3 text-dim">{q.note || t('clusters.question.codeNote')}</p>
          <form className="px-5 pb-4" onSubmit={(e) => { e.preventDefault(); if (digits(text)) onAnswer(digits(text)) }}>
            <input autoFocus inputMode="numeric" maxLength={12} placeholder={auto ? '123456' : '1234567'} value={text}
              onChange={(e) => typed(e.target.value)} aria-label={t('clusters.question.code')}
              className="h-14 w-full rounded-lg border-[1.5px] border-accent bg-window text-center text-3xl font-semibold
                tracking-[0.2em] tabular-nums outline-none placeholder:text-faint" />
          </form>
          {cluster && auto && <List><Row icon={ShieldCheck} label={t('clusters.question.noCode')} opens
            onPress={() => setHelp(true)} /></List>}
        </EDialog>
        {help && cluster && <AuthenticatorHelp cluster={cluster} onClose={() => setHelp(false)} />}
      </>
    )
  }

  return (
    <EDialog title={t('clusters.question.asking', { name: q.name })} width={440} onClose={cancel} actions={<>
      <EButton onClick={cancel}>{t('clusters.signIn.stop')}</EButton>
      <MainButton className="flex-1" onClick={send}>{t('clusters.question.send')}</MainButton>
    </>}>
      {q.prompt?.trim() && <p className="px-5 pb-1 whitespace-pre-wrap text-dim">{q.prompt.trim()}</p>}
      <form className="px-5 pb-2" onSubmit={(e) => { e.preventDefault(); send() }}>
        <Field label={t('clusters.question.answer')} type="password" value={text} autoFocus onChange={(e) => setText(e.target.value)} />
      </form>
      {q.remember !== undefined && <RememberPassword checked={remember} onChange={setRemember} />}
    </EDialog>
  )
}
