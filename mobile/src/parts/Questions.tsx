// What a login asks while it runs (hpc_hub/api/hub.py): a password, a 6-digit code, a yes or no, a web sign-in
// (the VPN's, in a page of its own: websignin.rs); and the desktop's Duo window while it waits for your phone, with
// Duo Mobile opened for you. The backend waits on a worker thread until question.answer arrives.
import { invoke } from '@tauri-apps/api/core'
import { useEffect, useRef, useState } from 'react'

import { duoMethod } from '@shared/components/clusters/duo'
import { DuoDialog } from '@shared/components/clusters/DuoDialog'
import { askAnswer } from '@shared/components/clusters/askAnswer'
import { copy } from '@shared/components/clusters/loginCopy'
import { InfoButton, StoreNote, usePasswordStore } from '@shared/components/clusters/PasswordStoreInfo'
import { load, useClusters } from '@shared/components/clusters/store'
import { useEvent } from '@shared/hooks'
import { t } from '@shared/i18n'
import { call } from '@shared/rpc'
import { DUO, type Question, type Session } from '@shared/types/clusters'
import { BackLayer, Button, Field, Sheet, useToast } from '../ui'

const digits = (text: string) => text.replace(/\s/g, '')
// our own Chrome window is the desktop's; the phone signs in in its own page (web-login)
const UNSUPPORTED: Question['kind'][] = ['chrome-window']
const inTauri = '__TAURI_INTERNALS__' in window
const demo = inTauri ? null : new URLSearchParams(location.search)

/** Design work in a plain browser: ?question=code|ask|confirm&cluster=sdsc shows that question. */
function demoQuestions(): Question[] {
  const kind = demo?.get('question') as Question['kind'] | null | undefined
  if (!kind) return []
  const cluster = demo?.get('cluster') ?? 'wulver'
  const prompt = kind === 'confirm' ? "The server looks different from last time. Connect anyway?"
    : kind === 'ask' ? 'Password:' : ''
  return [{ id: 'demo', kind, cluster, name: cluster, prompt, title: kind === 'confirm' ? 'Check the server' : undefined,
    remember: kind === 'ask' ? false : undefined }]
}

export function Questions() {
  const toast = useToast()
  const { clusters, sessions } = useClusters()
  const [questions, setQuestions] = useState<Question[]>(demoQuestions)
  const [text, setText] = useState('')
  const [remember, setRemember] = useState(false)  // Remember my password: unchecked at first (logins.py)
  const [info, setInfo] = useState(false)  // its (i): where the password is kept (PasswordStoreInfo.tsx)
  const store = usePasswordStore()
  useEffect(load, [])
  // the cluster's own name, from the cluster it is about
  const nameOf = (id: string, fallback = id) => clusters?.find((c) => c.id === id)?.name ?? fallback

  function answer(q: Question, value: string | null) {
    setQuestions((all) => all.filter((x) => x.id !== q.id))
    setText('')
    setRemember(false)
    setInfo(false)
    call('question.answer', { id: q.id, answer: value }).catch((e: Error) => toast(e.message))
  }

  // the sign-in page (websignin.rs) gets the saved login from the backend itself and answers with the token,
  // which goes straight back to the backend, never shown or kept
  const [signingIn, setSigningIn] = useState<string[]>([])
  async function webLogin(q: Question) {
    setSigningIn((all) => [...all, q.id])
    const req = { title: q.title ?? t('phone.questions.vpnSignIn', { name: nameOf(q.cluster, q.name) }), login_url: q.login_url,
      final_url: q.final_url, token_cookie: q.token_cookie, error_cookie: q.error_cookie, fill: q.fill ?? null }
    const done = await invoke<{ token: string; error: string }>('vpn_sign_in', { req })
      .catch((e) => ({ token: '', error: String((e as Error).message ?? e) }))
    setSigningIn((all) => all.filter((x) => x !== q.id))
    call('question.answer', { id: q.id, answer: JSON.stringify(done) }).catch(() => {})
  }

  useEvent<Question>('question', (q) => {
    if (UNSUPPORTED.includes(q.kind) || (q.kind === 'web-login' && !inTauri)) {
      call('question.answer', { id: q.id, answer: q.kind === 'chrome-window' ? 'in-app' : null }).catch(() => {})
      return
    }
    if (q.kind === 'web-login') {
      webLogin(q)
      return
    }
    setQuestions((all) => [...all.filter((x) => x.id !== q.id), q])
  })
  useEvent<{ id: string }>('question-done', ({ id }) => {
    if (signingIn.includes(id)) invoke('close_sign_in').catch(() => {})
    setQuestions((all) => all.filter((x) => x.id !== id))
  })
  const again = useRef('')  // Send a new push: cancelled, connect again once it has stopped
  useEvent<Session>('session', (s) => {
    if (again.current === s.id && (s.state === 'Disconnected' || s.state === 'Error')) {
      again.current = ''
      call('clusters.connect', { cluster: s.id, switch: true }).catch((e: Error) => toast(e.message))
      return
    }
    if (s.state === 'Error' && s.detail) toast(t('phone.questions.clusterError', { name: nameOf(s.id), detail: s.detail }))
  })

  // while the sign-in page is open, Duo is part of that page: no Duo screen, and Duo Mobile is not opened for it
  const duo = signingIn.length ? undefined : Object.values(sessions).find((s) => s.state === DUO)
  const newPush = (id: string) => {
    again.current = id
    call('clusters.cancel', { cluster: id }).catch((e: Error) => toast(e.message))
  }
  const resendDuo = (id: string) => call<{ sent: boolean; in: number }>('clusters.resend_duo', { cluster: id })
    .catch((e: Error) => { toast(e.message); throw e })
  const openDuo = () => {  // only the phone app can open Duo Mobile (not the demo in a browser)
    if (inTauri) invoke('open_duo').catch((e) => toast(String((e as Error).message ?? e)))
  }
  useEffect(() => {
    if (duo && !duo.duo_resend?.sending) openDuo() // once per push: it is sent by now, Duo Mobile shows it when it opens
  }, [duo?.id, duo?.duo_resend?.count ?? 0, !!duo?.duo_resend?.sending]) // eslint-disable-line react-hooks/exhaustive-deps
  const q = questions[0]
  if (q) {
    const stop = () => answer(q, null)
    const name = nameOf(q.cluster, q.name)
    if (q.kind === 'confirm') {
      return (
        <Sheet title={q.title ?? name} onClose={stop} actions={<>
          <Button className="flex-1" onClick={stop}>{t('phone.questions.stopSigningIn')}</Button>
          <Button kind="primary" className="flex-1" onClick={() => answer(q, 'yes')}>
            {q.yes || t('phone.questions.connectAnyway')}</Button></>}>
          <p className="whitespace-pre-wrap [overflow-wrap:anywhere] select-text">{q.prompt?.trim() || t('phone.questions.goOn')}</p>
        </Sheet>
      )
    }
    const code = q.kind === 'code'
    // "Password:" from the cluster is the field's label; a longer prompt stays above a "Password" field
    const prompt = q.prompt?.trim() ?? ''
    const short = !!prompt && prompt.length <= 40 && !prompt.includes('\n')
    const label = short ? prompt.replace(/:\s*$/, '') : t('phone.questions.password')
    const send = () => answer(q, code ? digits(text) : askAnswer(q, text, remember))
    return (
      <Sheet title={code ? t('phone.questions.codeFor', { name }) : copy.signIn({ name, org: '' })} onClose={stop}
        actions={<>
        <Button className="flex-1" onClick={stop}>{t('phone.questions.stopSigningIn')}</Button>
        <Button kind="primary" className="flex-1" disabled={code ? !digits(text) : !text} onClick={send}>
          {t('phone.questions.send')}</Button></>}>
        <form onSubmit={(e) => { e.preventDefault(); send() }}>
          {code
            ? <p className="mb-4">{q.note || t('phone.questions.typeCode')}</p>
            : prompt && !short && <p className="mb-2 whitespace-pre-wrap text-dim">{prompt}</p>}
          {code
            ? <input autoFocus inputMode="numeric" maxLength={12} placeholder={q.auto === false ? '1234567' : '123456'}
                value={text} aria-label={t('phone.questions.code')}
                onChange={(e) => {
                  setText(e.target.value)
                  // an authenticator's 6 digits send themselves; Duo's codes (texted ones are 7 digits) wait for Send
                  if (q.auto !== false && /^\d{6}$/.test(digits(e.target.value))) answer(q, digits(e.target.value))
                }}
                className="h-16 w-full rounded-[10px] border border-line-strong bg-window text-center text-3xl
                  font-semibold tracking-[0.2em] tabular-nums outline-none placeholder:text-line-strong
                  focus:border-accent focus:ring-1 focus:ring-accent" />
            : <Field label={label} type="password" autoFocus value={text} onChange={(e) => setText(e.target.value)} />}
          {!code && q.remember !== undefined && <>
            <div className="flex min-h-12 items-center gap-3">
              <label className="flex min-h-12 items-center gap-3">
                <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)}
                  className="size-5 accent-[var(--color-accent)]" />{t('clusters.question.rememberPassword')}</label>
              {store && <InfoButton open={info} onToggle={() => setInfo((o) => !o)} controls="remember-info" />}
            </div>
            {store && info && <StoreNote store={store} id="remember-info" className="mb-2 ml-8" />}
          </>}
        </form>
      </Sheet>
    )
  }
  if (duo) {
    const stop = () => call('clusters.cancel', { cluster: duo.id }).catch((e: Error) => toast(e.message))
    return <BackLayer key={duo.id} onBack={stop}>
      <DuoDialog name={nameOf(duo.id)} method={duoMethod(clusters?.find((c) => c.id === duo.id)?.duo_answer)}
        resend={duo.duo_resend} onResend={() => resendDuo(duo.id)}
        onCancel={stop} onRetry={() => newPush(duo.id)} /></BackLayer>
  }
  return null
}
