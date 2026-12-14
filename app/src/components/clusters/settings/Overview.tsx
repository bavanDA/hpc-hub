import { Bot, Code, Cpu, KeyRound, Server, ShieldCheck } from 'lucide-react'

import { t } from '../../../i18n'
import { summary, type Cluster, type SettingsInfo } from '../../../types/clusters'
import { ChoiceRow } from '../../e/ChoiceRow'
import { DUO_OPTIONS, duoMethod } from '../duo'
import { isServer, noSlurm } from '../server'
import { List } from '../../e/List'
import { Row } from '../../e/Row'
import { Section } from '../../e/Section'
import { Spinner } from '../../ui/Spinner'
import type { Part } from './changes'

/** Choice: a row that opens a list; the phone gives its own. */
export function Overview({ d, info, user, open, onAuthenticator, up, Choice = ChoiceRow }: {
  d: Cluster; info: SettingsInfo | null; user: string; open: (part: Part) => void; onAuthenticator: () => void
  up: (change: Partial<Cluster>) => void; Choice?: typeof ChoiceRow
}) {
  if (!info) return <div className="grid h-40 place-items-center"><Spinner size={28} /></div>
  const want = d.request_node_on_connect ?? true
  // a server you added: its name, address and port, the user name it signs in with (by key, no VPN, no Duo), Agents,
  // and VS Code only where Slurm runs its job
  if (isServer(d)) return <List>
    <Row icon={Server} label={t('clusters.server.label')} value={d.name} opens onPress={() => open('server')} />
    <Row icon={KeyRound} label={t('clusters.addServer.user')} value={user || t('clusters.settings.overview.notSet')} />
    {d.vscode && !noSlurm(d) && <Row icon={Code} label={t('clusters.settings.parts.vscode')} opens
      onPress={() => open('vscode')} />}
    {!!info.agents.length && <Row icon={Bot} label={t('clusters.settings.parts.agents')}
      sub={info.agents.map((a) => a.name).join(', ')} opens onPress={() => open('agents')} />}
  </List>
  return <>
    <List>
      <Row icon={KeyRound} label={t('clusters.settings.parts.login')} value={user || t('clusters.settings.overview.notSet')}
        opens onPress={() => open('login')} />
      {d.second_factor === 'code' && d.code_setup && <Row icon={ShieldCheck}
        label={t('clusters.settings.overview.authenticator')} opens
        onPress={onAuthenticator} />}
      {d.second_factor !== 'code' && <Choice label="Duo" value={duoMethod(d.duo_answer)} options={DUO_OPTIONS}
        onChange={(duo_answer) => up({ duo_answer })} />}
      <Row icon={Cpu} label={t('clusters.settings.parts.compute')}
        sub={want ? summary(d.profile) : t('clusters.settings.overview.off')} opens onPress={() => open('compute')} />
    </List>
    <Section title={t('clusters.settings.overview.advanced')} note={t('clusters.settings.overview.advancedNote')}>
      <Row icon={Server} label={t('clusters.settings.parts.server')} value={d.host} opens
        onPress={() => open('server')} />
      {d.vscode && <Row icon={Code} label={t('clusters.settings.parts.vscode')} opens onPress={() => open('vscode')} />}
      {!!info.agents.length && <Row icon={Bot} label={t('clusters.settings.parts.agents')} sub={info.agents.map((a) => a.name).join(', ')} opens
        onPress={() => open('agents')} />}
    </Section>
  </>
}
