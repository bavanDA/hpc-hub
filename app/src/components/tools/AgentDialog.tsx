import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import type { AgentInfo, Chats, ToolSetup } from '../../types/tools'
import { agentIcon } from '../agents/AgentIcon'
import { shortName } from '../clusters/loginCopy'
import { NodeFields } from '../clusters/node/NodeFields'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { SelectField } from '../e/SelectField'
import { EDialog } from '../e/EDialog'
import { MainButton } from '../e/MainButton'
import { Row } from '../e/Row'
import { SearchField } from '../e/SearchField'
import { Section } from '../e/Section'
import { TextArea } from '../e/TextArea'
import { ToggleRow } from '../e/ToggleRow'
import { basename } from '../files/format'
import { noted } from '../report/recent'
import { Spinner } from '../ui/Spinner'
import { FolderField } from './fields'
import { chatPlace, sendable, when } from './format'
import { startAgent } from './run'
import { useLiveAgentOptions } from './useLiveModels'

/** onBack: opened from another window (a project's Open), with an arrow back to it. */
export function AgentDialog({ setup, agent: a, project = '', onClose, onBack }:
  { setup: ToolSetup; agent: AgentInfo; project?: string; onClose: () => void; onBack?: () => void }) {
  const go = useGo()
  const s = a.settings
  const [remote, setRemote] = useState(s.remote)
  const [newNode, setNewNode] = useState(s.new_node)
  const [options, setOptions] = useState<Record<string, string>>(
    () => Object.fromEntries(a.options.map((o) => [o.key, String(s[o.key] ?? '')])))
  const shownOptions = useLiveAgentOptions(setup.connected ? setup.id : '', a.id, a.options, options.model ?? '')
  const [task, setTask] = useState('')
  const [profile, setProfile] = useState(a.profile)
  const [fits, setFits] = useState(true)
  const [folder, setFolder] = useState(project || s.workdir || '~')
  const [chats, setChats] = useState<Chats | null>(null)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')

  useEffect(() => {
    // the last list at once (reading chats can take seconds on a cold cluster), then the fresh one
    let fresh = false
    const where = { cluster: setup.id, agent: a.id, folder: project }
    call<Chats | null>('tools.chats_cached', where).then((c) => { if (c && !fresh) setChats(c) })
      .catch(noted('Could not read the saved chats'))
    call<Chats>('tools.chats', where)
      .then((c) => { fresh = true; setChats(c) })
      .catch((e: Error) => { fresh = true; setError(e.message) })
  }, [setup.id, a.id, project])

  // a server you added without Slurm: the agent runs on the server itself, no node to ask for
  const { clusters, sessions } = useClusters()
  const bare = noSlurm(clusters?.find((c) => c.id === setup.id), sessions[setup.id])
  const asks = !bare && (newNode || !setup.node)
  const run = (where: string, chatId: string, label = '') => {
    onClose()
    startAgent(setup.id, { agent: a.id, name: a.name, folder: where, chat_id: chatId, label, task: task.trim(),
      options, new_node: newNode && !bare, remote_control: remote, profile: asks ? sendable(profile) : null }, go)
  }

  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  const list = chats?.chats ?? []
  const shown = list.filter((c) => {
    const hay = `${c.name} ${c.first} ${c.last} ${c.cwd}`.toLowerCase()
    return words.every((w) => hay.includes(w))
  })
  const title = project ? t('terminals.tools.agent.titleIn', { agent: a.name, folder: basename(project) })
    : t('terminals.tools.agent.titleOn', { agent: a.name, cluster: shortName(setup) })
  const status = error ? t('terminals.tools.agent.couldNotRead', { error }) : !chats ? t('terminals.tools.agent.loading')
    : list.length ? (chats.cached ? t('terminals.tools.agent.checking') : '')
      : project ? t('terminals.tools.agent.noneHere') : t('terminals.tools.agent.none')

  return (
    <EDialog title={title} icon={agentIcon(a.id)} width={560} onClose={onClose} onBack={onBack}
      actions={<MainButton disabled={asks && !fits} onClick={() => run(folder.trim() || '~', '')}>{t('terminals.tools.agent.start')}</MainButton>}>
      <div className="px-5">
        <TextArea label={t('terminals.tools.agent.task')} value={task} rows={3} onChange={(e) => setTask(e.target.value)}
          placeholder={t('terminals.tools.agent.taskExample')} />
        <FolderField cluster={setup} value={folder} onChange={setFolder} />
      </div>
      <Section>
        {!bare && <ToggleRow label={t('terminals.tools.agent.newNode')} checked={newNode} onChange={setNewNode}
          sub={newNode ? t('terminals.tools.agent.newNodeOwn') : setup.node ? t('terminals.tools.agent.newNodeShares', { node: setup.node })
            : t('terminals.tools.agent.newNodeLater')} />}
        {a.remote_label && <ToggleRow label={a.remote_label} sub={a.remote_hint} checked={remote}
          onChange={setRemote} />}
        {shownOptions.map((o) => (
          <div key={o.key} className="border-b border-line px-5 pb-2">
            <SelectField label={o.label} value={options[o.key] ?? ''} options={o.choices}
              onChange={(v) => setOptions({ ...options, [o.key]: v })} />
          </div>
        ))}
      </Section>
      {asks && <section className="pt-5">
        <h3 className="px-5 pb-1 text-xs font-semibold tracking-wide text-dim uppercase">
          {newNode ? t('terminals.tools.node.newCompute') : t('terminals.tools.node.compute')}</h3>
        <p className="px-5 pb-2.5 text-sm text-dim">{newNode ? t('terminals.tools.agent.askedWhenStarts')
          : t('terminals.tools.node.noNode')}</p>
        <NodeFields cluster={setup.id} value={profile} onChange={setProfile} onValid={setFits} now />
      </section>}
      <Section title={project ? t('terminals.tools.agent.continueHere') : t('terminals.tools.agent.continue')} note={status || undefined}>
        {list.length > 6 && <div className="border-b border-line px-5 py-2">
          <SearchField value={query} onChange={setQuery} placeholder={t('terminals.tools.agent.search')} /></div>}
        {!chats && !error && <div className="grid place-items-center border-b border-line py-5"><Spinner /></div>}
        {shown.map((c) => (
          <Row key={c.id} label={c.name} onPress={() => run(c.cwd || '~', c.id, c.name.slice(0, 40))}
            sub={[when(c.mtime), chatPlace(c.cwd, folder, chats?.home ?? '')].filter(Boolean).join(' · ')} />
        ))}
      </Section>
    </EDialog>
  )
}
