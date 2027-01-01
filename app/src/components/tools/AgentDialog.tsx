import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import type { AgentInfo, Chats, KeyChoice, ToolSetup } from '../../types/tools'
import { shortName } from '../clusters/loginCopy'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { basename } from '../files/format'
import { noted } from '../report/recent'
import { sendable, short } from './format'
import { startAgent } from './run'
import { DesignA } from './start/DesignA'
import type { StartState } from './start/parts'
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
  const [key, setKey] = useState<KeyChoice>({ here: s.key_here ?? false, dollars: s.key_dollars ?? 5, hours: s.key_hours ?? 8 })
  const [task, setTask] = useState('')
  const [profile, setProfile] = useState(a.profile)
  const [fits, setFits] = useState(true)
  const [folder, setFolder] = useState(project || s.workdir || '~')
  const [chats, setChats] = useState<Chats | null>(null)
  const [error, setError] = useState('')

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
      options, new_node: newNode && !bare, remote_control: remote, profile: asks ? sendable(profile) : null,
      ...(a.id === 'claude' && { key }) }, go)
  }

  const title = project ? t('terminals.tools.agent.titleIn', { agent: a.name, folder: basename(project) })
    : t('terminals.tools.agent.titleOn', { agent: a.name, cluster: shortName(setup) })
  const list = chats?.chats ?? []
  const home = chats?.home ?? ''
  const status = error ? t('terminals.tools.agent.couldNotRead', { error })
    : chats && !list.length ? t(project ? 'terminals.tools.agent.noneHere' : 'terminals.tools.agent.none')
      : chats?.cached ? t('terminals.tools.agent.checking') : ''
  const folders = [...new Set([project || s.workdir || '~', ...list.map((c) => short(c.cwd, home) || '~')])].slice(0, 5)
  const x: StartState = { setup, agent: a, title, home, folder, setFolder, folders, chats: list, loading: !chats && !error, status,
    task, setTask, options: shownOptions, values: options, setValue: (key, v) => setOptions({ ...options, [key]: v }),
    remote: remote && !key.here, setRemote, key, setKey, bare, newNode, setNewNode, asks, profile, setProfile, fits, setFits, onClose, onBack,
    start: (where, chat) => run(where, chat?.id ?? '', chat?.name.slice(0, 40)) }
  return <DesignA x={x} />
}
