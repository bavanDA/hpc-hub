// The parts of an agent's start window (DesignA.tsx).
import { Clock, Search } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { t } from '../../../i18n'
import type { AgentInfo, AgentOption, Chat, KeyChoice, ToolSetup } from '../../../types/tools'
import type { Profile } from '../../../types/clusters'
import { NodeFields } from '../../clusters/node/NodeFields'
import { SelectField } from '../../e/SelectField'
import { TextArea } from '../../e/TextArea'
import { ToggleRow } from '../../e/ToggleRow'
import { FolderPicker } from '../../projects/FolderPicker'
import { short, when } from '../format'
import { KeyPart } from './KeyPart'

export type StartState = {
  setup: ToolSetup; agent: AgentInfo; title: string; home: string
  folder: string; setFolder: (f: string) => void
  folders: string[]  // the ones used lately, newest first
  chats: Chat[]; loading: boolean; status: string
  task: string; setTask: (s: string) => void
  options: AgentOption[]; values: Record<string, string>; setValue: (key: string, v: string) => void
  remote: boolean; setRemote: (on: boolean) => void
  key: KeyChoice; setKey: (k: KeyChoice) => void  // Claude only
  bare: boolean; newNode: boolean; setNewNode: (on: boolean) => void
  asks: boolean  // it has to ask for a node
  profile: Profile; setProfile: (p: Profile) => void; fits: boolean; setFits: (ok: boolean) => void
  start: (folder: string, chat?: Chat) => void
  onClose: () => void; onBack?: () => void
}

export const said = (x: StartState, key: string) => {
  const o = x.options.find((one) => one.key === key)
  return o?.choices.find(([v]) => v === (x.values[key] ?? ''))?.[1] ?? ''
}
export const nodeWords = (x: StartState) => (x.bare ? '' : x.newNode || !x.setup.node ? t('terminals.start.newNode') : t('terminals.start.node', { node: x.setup.node }))

/** The value itself, short: "Opus 5.6", "Low effort". A default says what it is, never "Default". */
const words = (o: string, text: string) => {
  const plain = text.replace(' (default)', '')
  if (/^default$/i.test(plain)) return t('terminals.start.default', { label: o })
  return /effort/i.test(o) ? t('terminals.start.effort', { value: plain }) : plain
}
/** "Opus 5.6 · Auto · Low effort · Node n0042": all settings in a line, after the first message if there is one. */
export const summary = (x: StartState) => [x.task.trim() && t('terminals.start.withMessage'), ...x.options.map((o) => words(o.label, said(x, o.key))),
  x.agent.id === 'claude' && x.key.here && t('terminals.start.key.summary', { dollars: x.key.dollars }), nodeWords(x), x.remote && t('terminals.start.remote')].filter(Boolean).join(' · ')

export const chatSub = (x: StartState, c: Chat) => `${when(c.mtime)} · ${short(c.cwd, x.home) || '~'}`
export const matches = (chats: Chat[], q: string) => {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean)
  return chats.filter((c) => words.every((w) => `${c.name} ${c.first} ${c.last} ${c.cwd}`.toLowerCase().includes(w)))
}

export function SearchBox({ value, onChange }: { value: string; onChange: (s: string) => void }) {
  return (
    <label className="flex h-9 items-center gap-2 rounded-lg bg-inset px-3 text-dim focus-within:ring-1 focus-within:ring-accent">
      <Search size={15} className="shrink-0" />
      <input value={value} onChange={(e) => onChange(e.target.value)} placeholder={t('terminals.start.search')} aria-label={t('terminals.start.search')}
        className="min-w-0 flex-1 bg-transparent text-text outline-none placeholder:text-dim" />
    </label>
  )
}

/** The first message. With no node yet it waits for one, which can take hours: the words say what it is for. */
export function Message({ x }: { x: StartState }) {
  if (!x.asks) return (
    <>
      <TextArea label={t('terminals.start.first')} rows={2} value={x.task} onChange={(e) => x.setTask(e.target.value)}
        placeholder={t('terminals.start.example')} />
      <p className="text-sm text-dim">{t('terminals.start.rightAway', { agent: x.agent.name })}</p>
    </>
  )
  return (
    <>
      <p className="flex items-center gap-2 font-semibold"><Clock size={16} className="shrink-0" />{t('terminals.start.whileWaiting')}</p>
      <p className="pt-0.5 text-sm text-dim">{t('terminals.start.waits', { agent: x.agent.name })}</p>
      <TextArea label={t('terminals.start.whenReady', { agent: x.agent.name })} rows={2} value={x.task}
        onChange={(e) => x.setTask(e.target.value)} placeholder={t('terminals.start.example')} />
    </>
  )
}

/** The bottom of a window: the message, then its button, always in view. */
export function MessageFoot({ x, children }: { x: StartState; children: ReactNode }) {
  return <div className="min-w-0 flex-1"><Message x={x} /><div className="flex pt-2 [&>button]:h-11">{children}</div></div>
}

/** message: false where the window already has a message box. */
export function Settings({ x, message = true }: { x: StartState; message?: boolean }) {
  return (
    <div className="border-t border-line">
      {x.options.map((o) => (
        <div key={o.key} className="border-b border-line px-5 pb-2">
          <SelectField label={o.label} value={x.values[o.key] ?? ''} options={o.choices} onChange={(v) => x.setValue(o.key, v)} />
        </div>
      ))}
      {!x.bare && <ToggleRow label={t('terminals.start.useNewNode')} checked={x.newNode} onChange={x.setNewNode}
        sub={x.newNode ? t('terminals.start.justFor') : x.setup.node ? t('terminals.start.shares', { node: x.setup.node }) : t('terminals.start.sharesLater')} />}
      {x.agent.id === 'claude' && <KeyPart choice={x.key} onChange={x.setKey} />}
      {x.agent.remote_label && !x.key.here && <ToggleRow label={x.agent.remote_label} sub={x.agent.remote_hint} checked={x.remote}
        onChange={x.setRemote} />}
      {message && <div className="px-5 pt-2 pb-1"><Message x={x} /></div>}
    </div>
  )
}

export function NodePart({ x }: { x: StartState }) {
  return (
    <div className="pt-4">
      <h3 className="px-5 font-semibold">{t('terminals.start.computeNode')}</h3>
      <p className="px-5 pb-2.5 text-sm text-dim">{t('terminals.start.needsNode', { agent: x.agent.name })}</p>
      <NodeFields cluster={x.setup.id} value={x.profile} onChange={x.setProfile} onValid={x.setFits} now />
    </div>
  )
}

/** Opens the folder window; children: the button's look. */
export function Browse({ x, className, children, onPick }:
  { x: StartState; className: string; children: ReactNode; onPick: (folder: string) => void }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" className={className} onClick={() => setOpen(true)}>{children}</button>
      {open && <FolderPicker cluster={{ id: x.setup.id, name: x.setup.name, connected: true }} start={x.folder || '~'}
        onPick={onPick} onClose={() => setOpen(false)} />}
    </>
  )
}
