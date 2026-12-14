import { useState, type ReactNode } from 'react'

import { t } from '../../../i18n'
import { call } from '../../../rpc'
import type { MyKey, ServerKeys } from '../../../types/clusters'
import { EButton } from '../../e/EButton'
import { BOX } from '../../e/styles'
import { Spinner } from '../../ui/Spinner'
import { pickKeyFile } from '../pickKeyFile'
import { setDraft, type Choice, type Draft } from './draft'

const home = (path: string) => path.replace(/^(\/home\/[^/]+|\/Users\/[^/]+|[A-Za-z]:\\Users\\[^\\]+)(?=[/\\])/, '~')

function Option({ on, disabled = false, label, onPick, children, action }: {
  on: boolean; disabled?: boolean; label: string; onPick: () => void; children?: ReactNode; action?: ReactNode
}) {
  return (
    <div className={`flex items-start gap-3 border-t border-line px-3.5 py-2.5 first:border-t-0
      ${disabled ? 'opacity-50' : ''}`}>
      <input type="radio" name="server-key" checked={on} disabled={disabled} onChange={onPick} aria-label={label}
        className="mt-1 size-4 shrink-0 accent-accent" />
      <div className="min-w-0 flex-1">
        <button type="button" disabled={disabled} onClick={onPick} className="text-left font-semibold">{label}</button>
        {children}
      </div>
      {action}
    </div>
  )
}

/** Three ways to the key: the default one in ~/.ssh, another key file, or a new key HPC Hub makes. */
export function KeyChoice({ keys, d, onPicked }: { keys: ServerKeys | null; d: Draft; onPicked: () => void }) {
  const [busy, setBusy] = useState<'' | 'make' | 'use'>('')
  const [error, setError] = useState('')
  if (!keys) return <div className="grid h-24 place-items-center"><Spinner /></div>
  const pick = (choice: Choice) => { setDraft({ choice }); setError(''); onPicked() }
  const newFile = `~/.ssh/${keys.new_name}`

  const takePath = (path: string) => {
    const p = path.trim()
    if (!p) return
    if (d.otherKey?.path === p) return
    setBusy('use')
    setError('')
    call<MyKey>('servers.use_key', { path: p })
      .then((k) => setDraft({ other: k.path, otherKey: k }))
      .catch((e: Error) => { setDraft({ otherKey: null }); setError(e.message) })
      .finally(() => setBusy(''))
  }
  const choose = async () => {
    const path = await pickKeyFile()
    if (!path) return
    setDraft({ choice: 'other', other: path, otherKey: null })
    onPicked()
    takePath(path)
  }
  const make = () => {
    setBusy('make')
    setError('')
    call<MyKey>('servers.make_key')
      .then((k) => { setDraft({ made: k, choice: 'new' }); onPicked() })
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(''))
  }

  return (
    <div>
      <h3 className="pb-1.5 text-sm font-semibold text-dim">{t('clusters.addServer.key')}</h3>
      <div className="rounded-lg border border-line bg-card">
        <Option on={d.choice === 'default'} disabled={!keys.default} label={t('clusters.addServer.keyDefault')}
          onPick={() => pick('default')}>
          <div className="truncate font-mono text-sm text-dim">
            {keys.default ? home(keys.default.path) : t('clusters.addServer.keyNone')}</div>
        </Option>
        <Option on={d.choice === 'other'} label={t('clusters.addServer.keyOther')} onPick={() => pick('other')}>
          <div className="mt-1.5 flex gap-2">
            <input value={d.other} spellCheck={false} placeholder="~/.ssh/…" list="server-keys"
              aria-label={t('clusters.addServer.keyOther')}
              onFocus={() => d.choice !== 'other' && pick('other')}
              onChange={(e) => setDraft({ other: e.target.value, otherKey: null })}
              onBlur={(e) => takePath(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); takePath(d.other) } }}
              className={`h-9 min-w-0 flex-1 font-mono text-sm ${BOX}`} />
            <datalist id="server-keys">
              {keys.keys.filter((k) => k.path !== keys.default?.path)
                .map((k) => <option key={k.path} value={k.path.replace(/\.pub$/, '')} />)}
            </datalist>
            <EButton small className="h-9" onClick={choose}>
              {busy === 'use' && <Spinner size={14} />}{t('clusters.addServer.choose')}</EButton>
          </div>
        </Option>
        <Option on={d.choice === 'new'} label={t('clusters.addServer.keyNew')} onPick={() => pick('new')}
          action={!d.made && <EButton small onClick={make} disabled={busy === 'make'}>
            {busy === 'make' && <Spinner size={14} />}
            {keys.new_exists ? t('clusters.addServer.useIt') : t('clusters.addServer.makeIt')}</EButton>}>
          <div className="text-sm text-dim">
            {d.made ? t('clusters.addServer.keyMade', { file: home(d.made.path) })
              : keys.new_exists ? t('clusters.addServer.keyNewThere', { file: newFile })
                : t('clusters.addServer.keyNewText', { file: newFile })}</div>
        </Option>
      </div>
      {error && <p className="pt-1.5 text-sm text-bad">{error}</p>}
    </div>
  )
}
