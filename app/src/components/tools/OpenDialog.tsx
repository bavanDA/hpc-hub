import { Code, FileCode2, FolderOpen, SquareTerminal, Users, type LucideIcon } from 'lucide-react'
import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { agentIcon } from '../agents/AgentIcon'
import { EDialog } from '../e/EDialog'
import { List } from '../e/List'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { noted } from '../report/recent'
import { Spinner } from '../ui/Spinner'
import { useToast } from '../useToast'
import { whenConnected } from './run'
import { useClusters } from '../clusters/store'
import { noSlurm } from '../clusters/server'
import { useTools } from './useTools'

// functions, so the words are read when the window shows, not once when this file loads
const places = (): [string, string, LucideIcon][] => [['code', t('terminals.tools.open.code'), FileCode2],
  ['files', t('terminals.tools.open.files'), FolderOpen], ['terminal', t('terminals.tools.open.terminal'), SquareTerminal],
  ['vscode', 'VS Code', Code]]
const agents = (): [string, string, LucideIcon][] => [['agent:claude', 'Claude', agentIcon('claude')],
  ['agent:codex', 'ChatGPT', agentIcon('codex')], ['agent:agy', 'Antigravity', agentIcon('agy')],
  ['agent:cursor', 'Cursor', agentIcon('cursor')], ['ask', t('terminals.tools.open.askAll'), Users]]

export type Extra = { label: string; icon: LucideIcon; onPick: () => void }

/** prepare: runs once connected and answers the folder (a project's path with ~ expanded, see useTools). extra:
 *  more rows at the end (a project's LaTeX). */
export function OpenDialog({ name, cluster, clusterName, folder, prepare, extra = [], onClose }: {
  name: string; cluster: string; clusterName: string; folder: string; prepare?: () => Promise<string>
  extra?: Extra[]; onClose: () => void
}) {
  const go = useGo()
  const toast = useToast()
  const tools = useTools()
  const { clusters, sessions } = useClusters()
  const bare = noSlurm(clusters?.find((c) => c.id === cluster), sessions[cluster])  // no VS Code there: no Slurm
  const [busy, setBusy] = useState('')
  const [away, setAway] = useState(false)  // the next window is up
  useEffect(() => { if (away && !tools.dialog) onClose() }, [away, tools.dialog, onClose])

  const pick = async (key: string) => {
    if (busy) return
    setBusy(key)
    if (key === 'code') {
      prepare?.().catch(noted('Could not get the folder ready for VS Code'))
      go('code', { cluster, folder })
      onClose()
      return
    }
    if (key === 'terminal') {
      try {
        await whenConnected(cluster, clusterName)
        const where = prepare ? await prepare() : folder
        go('terminals', { cluster, new: '1', folder: where })
        onClose()
      } catch (e) {
        toast((e as Error).message)
        setBusy('')
      }
      return
    }
    const r = await tools.open(cluster, clusterName, key, folder, prepare, () => setAway(false))
    setBusy('')
    if (r === 'window') setAway(true)
    else if (r === 'done') onClose()
  }

  const row = ([key, label, icon]: [string, string, LucideIcon]) => (
    <Row key={key} icon={icon} label={label} opens={busy !== key} onPress={() => void pick(key)}>
      {busy === key && <Spinner />}</Row>
  )
  return (
    <>
      {!away && <EDialog title={t('terminals.tools.open.title', { name })} width={440} onClose={onClose}>
        <List>{places().filter(([key]) => key !== 'vscode' || !bare).map(row)}</List>
        <Section title={t('terminals.tools.open.agents')}>{agents().map(row)}</Section>
        {extra.length > 0 && <div className="pt-5"><List>
          {extra.map((x) => <Row key={x.label} icon={x.icon} label={x.label} opens
            onPress={() => { onClose(); x.onPick() }} />)}
        </List></div>}
      </EDialog>}
      {tools.dialog}
    </>
  )
}
