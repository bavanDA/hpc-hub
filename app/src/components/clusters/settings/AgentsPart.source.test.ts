// Settings, Agents: Antigravity's and Cursor's Model lists come from the cluster (chat.agy_models, chat.cursor_models)
// only while it is connected, as in the Start dialogs; not connected, the built-in list shows and nothing is asked.
import { describe, expect, it } from 'vitest'

import part from './AgentsPart.tsx?raw'
import dialog from '../SettingsDialog.tsx?raw'

describe('live model lists in Cluster Settings', () => {
  it('asks the cluster for models only while it is connected', () => {
    expect(part).toContain("useLiveAgentOptions(cluster, a.id, a.options, String(s.model ?? ''))")
    expect(part).toContain("cluster={connected ? d.id : ''}")
    expect(dialog).toContain('<AgentsPart d={d} agents={info?.agents ?? []} up={up} connected={!!session?.connected} />')
  })
})
