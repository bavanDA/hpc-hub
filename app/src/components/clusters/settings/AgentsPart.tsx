import { t } from '../../../i18n'
import type { AgentId, AgentSettings, Cluster, SettingsInfo } from '../../../types/clusters'
import { agentIcon } from '../../agents/AgentIcon'
import { SelectField } from '../../e/SelectField'
import { Field } from '../../e/Field'
import { Section } from '../../e/Section'
import { ToggleRow } from '../../e/ToggleRow'
import { useLiveAgentOptions } from '../../tools/useLiveModels'

function AgentSection({ clusterId, a, s, upAgent }: {
  clusterId: string; a: SettingsInfo['agents'][number]; s: AgentSettings
  upAgent: (id: AgentId, change: Partial<AgentSettings>) => void
}) {
  const shownOptions = useLiveAgentOptions(clusterId, a.id, a.options, String(s.model ?? ''))
  return (
    <Section title={a.name} icon={agentIcon(a.id)}>
      <ToggleRow label={t('clusters.settings.agents.ownNode')}
        sub={s.new_node ? undefined : t('clusters.settings.agents.ownNodeOff')}
        checked={s.new_node} onChange={(new_node) => upAgent(a.id, { new_node })} />
      {a.remote_label && <ToggleRow label={a.remote_label} sub={a.remote_hint} checked={s.remote}
        onChange={(remote) => upAgent(a.id, { remote })} />}
      {shownOptions.map((o) => (
        <div key={o.key} className="border-b border-line px-5 pb-2">
          <SelectField label={o.label} value={String(s[o.key] ?? '')} options={o.choices}
            onChange={(x) => upAgent(a.id, { [o.key]: x })} />
        </div>
      ))}
      <div className="border-b border-line px-5 pb-2">
        <Field label={t('clusters.settings.agents.folder')} value={s.workdir === '~' ? '' : s.workdir}
          placeholder={t('clusters.settings.agents.homeFolder')}
          onChange={(e) => upAgent(a.id, { workdir: e.target.value || '~' })} />
      </div>
    </Section>
  )
}

export function AgentsPart({ d, agents, up }: {
  d: Cluster; agents: SettingsInfo['agents']; up: (change: Partial<Cluster>) => void
}) {
  const upAgent = (id: AgentId, change: Partial<AgentSettings>) => up({ [id]: { ...d[id]!, ...change } })
  return agents.map((a) => {
    const s = d[a.id]
    if (!s) return null
    return <AgentSection key={a.id} clusterId={d.id} a={a} s={s} upAgent={upAgent} />
  })
}
