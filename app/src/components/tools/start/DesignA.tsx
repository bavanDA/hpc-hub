// One list: New chat on top, your chats under it. New chat then asks for the folder, and a click starts it.
import { Folder, FolderOpen, MessageSquarePlus, SlidersHorizontal } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../../i18n'
import type { Chat } from '../../../types/tools'
import { agentIcon } from '../../agents/AgentIcon'
import { EDialog } from '../../e/EDialog'
import { MainButton } from '../../e/MainButton'
import { Row } from '../../e/Row'
import { Spinner } from '../../ui/Spinner'
import { Browse, chatSub, matches, MessageFoot, NodePart, SearchBox, Settings, summary, type StartState } from './parts'

type Step = 'list' | 'folder' | 'settings' | { go: string; chat?: Chat }

export function DesignA({ x }: { x: StartState }) {
  const [step, setStep] = useState<Step>('list')
  const [from, setFrom] = useState<Step>('list')
  const [q, setQ] = useState('')
  const pick = (go: string, chat?: Chat) => (x.asks ? setStep({ go, chat }) : x.start(go, chat))
  const settings = (
    <button type="button" onClick={() => { setFrom(step); setStep('settings') }} className="flex min-h-12 w-full items-center
      gap-3 px-5 py-2 text-left text-sm text-dim hover:bg-hover active:bg-pressed">
      <SlidersHorizontal size={16} className="shrink-0" /><span className="min-w-0 flex-1">{summary(x)}</span>
      <span className="font-semibold text-text">{t('terminals.start.change')}</span></button>)

  if (step === 'settings') return (
    <EDialog title={t('terminals.start.settings')} width={480} onClose={x.onClose} onBack={() => setStep(from)}
      actions={<MainButton onClick={() => setStep(from)}>{t('terminals.start.done')}</MainButton>}><Settings x={x} message={!x.asks} /></EDialog>
  )
  if (typeof step === 'object') return (
    <EDialog title={step.chat?.name ?? t('terminals.start.newChat')} width={480} onClose={x.onClose} onBack={() => setStep(step.chat ? 'list' : 'folder')}
      actions={<MessageFoot x={x}><MainButton disabled={!x.fits} onClick={() => x.start(step.go, step.chat)}>{t('terminals.start.start')}</MainButton></MessageFoot>}><NodePart x={x} /></EDialog>
  )
  if (step === 'folder') return (
    <EDialog title={t('terminals.start.where')} width={480} onClose={x.onClose} onBack={() => setStep('list')} footer={settings}>
      <div className="border-t border-line">
        {x.folders.map((f) => <Row key={f} icon={Folder} label={f} opens onPress={() => pick(f)} />)}
        <Browse x={x} onPick={(f) => pick(f)} className="flex min-h-12 w-full items-center gap-3 px-5 py-2 text-left
          hover:bg-hover active:bg-pressed"><FolderOpen size={18} className="shrink-0 text-dim" />{t('terminals.start.another')}</Browse>
      </div>
    </EDialog>
  )
  return (
    <EDialog title={x.title} icon={agentIcon(x.agent.id)} width={480} onClose={x.onClose} onBack={x.onBack} footer={settings}>
      <div className="px-5 pb-4">
        <button type="button" onClick={() => setStep('folder')} className="flex h-14 w-full items-center gap-3 rounded-xl
          bg-accent px-4 text-left font-semibold text-on-accent hover:bg-accent-hover active:bg-accent-pressed">
          <MessageSquarePlus size={20} />{t('terminals.start.newChat')}</button>
      </div>
      <div className="px-5 pb-3"><SearchBox value={q} onChange={setQ} /></div>
      <div className="border-t border-line">
        {x.loading && <div className="grid place-items-center py-5"><Spinner /></div>}
        {matches(x.chats, q).map((c) => <Row key={c.id} label={c.name} sub={chatSub(x, c)} opens onPress={() => pick(c.cwd || '~', c)} />)}
        {x.status && <p className="px-5 py-3 text-sm text-dim">{x.status}</p>}
      </div>
    </EDialog>
  )
}
