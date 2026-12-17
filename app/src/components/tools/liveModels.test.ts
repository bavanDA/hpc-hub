import { describe, expect, it } from 'vitest'

import type { AgentModel } from '../chat/agentModels'
import type { AgentOption } from '../../types/tools'
import { defaultModelSlug, liveModelsMethod, mergeModelChoices } from './liveModels'

const BASE: AgentOption[] = [
  { key: 'model', label: 'Model', choices: [['', 'Default'], ['gemini-4-neon-high', 'Gemini 4 Neon'], ['claude-opus-5-5-high', 'Claude Opus 5.5']] },
  { key: 'effort', label: 'Effort', choices: [['', 'Default'], ['low', 'Low'], ['high', 'High']] },
]

describe('liveModels', () => {
  it('maps live model RPCs only for agents with cluster CLI model lists', () => {
    expect(liveModelsMethod('agy')).toBe('chat.agy_models')
    expect(liveModelsMethod('cursor')).toBe('chat.cursor_models')
    expect(liveModelsMethod('claude')).toBeNull()
    expect(liveModelsMethod('codex')).toBeNull()
  })

  it('picks the default effort slug, else first effort, else base slug', () => {
    const withDefault: AgentModel = {
      slug: 'gemini-4-neon', name: 'Gemini 4 Neon', default: 'high',
      efforts: [{ value: 'low', slug: 'gemini-4-neon-low' }, { value: 'high', slug: 'gemini-4-neon-high' }],
    }
    const noMatch: AgentModel = {
      slug: 'gemini-4-carbon', name: 'Gemini 4 Carbon', default: 'xhigh',
      efforts: [{ value: 'low', slug: 'gemini-4-carbon-low' }],
    }
    const plain: AgentModel = { slug: 'auto', name: 'Auto', default: '', efforts: [] }
    expect(defaultModelSlug(withDefault)).toBe('gemini-4-neon-high')
    expect(defaultModelSlug(noMatch)).toBe('gemini-4-carbon-low')
    expect(defaultModelSlug(plain)).toBe('auto')
  })

  it('replaces stale model choices with live cluster models while keeping Default and saved picks', () => {
    const live: AgentModel[] = [
      { slug: 'gemini-4-neon', name: 'Gemini 4 Neon', default: 'high',
        efforts: [{ value: 'high', slug: 'gemini-4-neon-high' }] },
      { slug: 'gemini-4.5-pro', name: 'Gemini 4.5 Pro', default: 'high',
        efforts: [{ value: 'high', slug: 'gemini-4.5-pro-high' }] },
    ]
    const merged = mergeModelChoices(BASE, live)
    expect(merged[0].choices).toEqual([
      ['', 'Default'],
      ['gemini-4-neon-high', 'Gemini 4 Neon'],
      ['gemini-4.5-pro-high', 'Gemini 4.5 Pro'],
    ])
    expect(merged[1]).toBe(BASE[1])  // non-model options untouched

    const withSaved = mergeModelChoices(BASE, live, 'claude-opus-5-5-high')
    expect(withSaved[0].choices.at(-1)).toEqual(['claude-opus-5-5-high', 'Claude Opus 5.5'])

    expect(mergeModelChoices(BASE, [])).toBe(BASE)
  })
})
