import { useEffect, useState } from 'react'

import { t } from '../../i18n'
import { useGo } from '../../nav'
import { call } from '../../rpc'
import type { ToolSetup } from '../../types/tools'
import { agentIcon } from '../agents/AgentIcon'
import { shortName } from '../clusters/loginCopy'
import { NodeFields } from '../clusters/node/NodeFields'
import { noSlurm } from '../clusters/server'
import { useClusters } from '../clusters/store'
import { EDialog } from '../e/EDialog'
import { Field } from '../e/Field'
import { IconToggleRow } from '../e/IconToggleRow'
import { List } from '../e/List'
import { MainButton } from '../e/MainButton'
import { Row } from '../e/Row'
import { Section } from '../e/Section'
import { TextArea } from '../e/TextArea'
import { ToggleRow } from '../e/ToggleRow'
import { FolderField } from './fields'
import { answersFolder, sendable } from './format'
import { startAsk } from './run'

export function AskAllDialog({ setup, folder: start = '', onClose, onBack }:
  { setup: ToolSetup; folder?: string; onClose: () => void; onBack?: () => void }) {
  const go = useGo()
  const claude = setup.agents.find((a) => a.id === 'claude')
  const [folder, setFolderState] = useState(start || claude?.settings.workdir || '~')
  const [out, setOut] = useState('')  // empty: a new folder for this ask inside the folder (answersFolder)
  const [prompt, setPrompt] = useState('')
  const [picked, setPicked] = useState<Record<string, boolean>>(
    () => Object.fromEntries(setup.agents.map((a) => [a.id, true])))
  const [found, setFound] = useState<string[] | null>(null)
  const [checkError, setCheckError] = useState(false)
  const [discuss, setDiscuss] = useState(false)
  const [profile, setProfile] = useState(setup.profile)
  const [fits, setFits] = useState(true)
  const { clusters, sessions } = useClusters()
  const bare = noSlurm(clusters?.find((c) => c.id === setup.id), sessions[setup.id])  // the server itself runs it
  const [remember, setRemember] = useState(true)
  const [note, setNote] = useState('')

  useEffect(() => {
    call<string[]>('tools.installed', { cluster: setup.id }).then(setFound).catch(() => setCheckError(true))
  }, [setup.id])

  const setFolder = setFolderState
  const usable = (id: string) => !found || found.includes(id)
  const chosen = setup.agents.filter((a) => picked[a.id] && usable(a.id)).map((a) => a.id)

  const ask = () => {
    if (!prompt.trim()) { setNote(t('terminals.tools.askAll.promptFirst')); return }
    if (!chosen.length) { setNote(t('terminals.tools.askAll.pickAgent')); return }
    const where = folder.trim() || '~'
    onClose()
    startAsk(setup.id, { folder: where, out: out.trim() || answersFolder(where), prompt, agents: chosen, discuss,
      profile: setup.node || bare ? null : sendable(profile), remember }, go)
  }

  return (
    <EDialog title={t('terminals.tools.askAll.title', { cluster: shortName(setup) })} width={560} onClose={onClose} onBack={onBack}
      actions={<MainButton disabled={!setup.node && !bare && !fits} onClick={ask}>{t('terminals.tools.askAll.ask')}</MainButton>}>
      <div className="px-5">
        {note && <p className="pb-1 font-semibold text-bad">{note}</p>}
        <TextArea label={t('terminals.tools.askAll.prompt')} value={prompt} rows={5} autoFocus
          onChange={(e) => { setPrompt(e.target.value); setNote('') }}
          placeholder={t('terminals.tools.askAll.promptExample')} />
        <FolderField cluster={setup} value={folder} onChange={setFolder} />
        <Field label={t('terminals.tools.askAll.answersTo')} value={out} placeholder={t('terminals.tools.askAll.answersToPlaceholder')}
          onChange={(e) => setOut(e.target.value)} />
      </div>
      <Section title={t('terminals.tools.askAll.who')} note={checkError ? t('terminals.tools.askAll.couldNotCheck')
        : !found ? t('terminals.tools.askAll.checking') : undefined}>
        {setup.agents.map((a) => (
          <IconToggleRow key={a.id} icon={agentIcon(a.id)} label={a.name} disabled={!usable(a.id)}
            checked={Boolean(picked[a.id]) && usable(a.id)} sub={usable(a.id) ? undefined : t('terminals.tools.askAll.notInstalled')}
            onChange={(on) => { if (usable(a.id)) { setPicked({ ...picked, [a.id]: on }); setNote('') } }} />
        ))}
        <ToggleRow label={t('terminals.tools.askAll.discuss')} checked={discuss} onChange={setDiscuss}
          sub={t('terminals.tools.askAll.discussNote')} />
      </Section>
      {bare ? null : setup.node
        ? <div className="pt-5"><List><Row label={t('terminals.tools.node.compute')} value={setup.node} /></List></div>
        : <>
            <section className="pt-5">
              <h3 className="px-5 pb-1 text-xs font-semibold tracking-wide text-dim uppercase">{t('terminals.tools.node.compute')}</h3>
              <p className="px-5 pb-2.5 text-sm text-dim">{t('terminals.tools.node.noNode')}</p>
              <NodeFields cluster={setup.id} value={profile} onChange={setProfile} onValid={setFits} now />
            </section>
            <Section><ToggleRow label={t('terminals.tools.askAll.rememberSize')} checked={remember} onChange={setRemember} /></Section>
          </>}
    </EDialog>
  )
}
