// Model and Effort menus for Antigravity (agy) and Cursor (cursor-agent), mirroring Codex's picker.
import { t, type TextKey } from '../../i18n'

export type AgentModel = {
  slug: string
  name: string
  default: string
  efforts: { value: string; slug: string }[]
}

const LEVELS: Record<string, TextKey> = {
  none: 'terminals.chat.level.none',
  minimal: 'terminals.chat.level.minimal',
  low: 'terminals.chat.level.low',
  medium: 'terminals.chat.level.medium',
  high: 'terminals.chat.level.high',
  xhigh: 'terminals.chat.level.xhigh',
  max: 'terminals.chat.level.max',
  ultra: 'terminals.chat.level.ultra',
}

export const AGY_FALLBACK: AgentModel[] = [
  { slug: 'gemini-4-neon', name: 'Gemini Neon', default: 'high',
    efforts: ['low', 'medium', 'high', 'xhigh'].map((v) => ({ value: v, slug: `gemini-4-neon-${v}` })) },
  { slug: 'gemini-4-carbon', name: 'Gemini Carbon', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `gemini-4-carbon-${v}` })) },
  { slug: 'gemini-helium', name: 'Gemini Helium', default: 'high',
    efforts: ['low', 'medium', 'high', 'xhigh'].map((v) => ({ value: v, slug: `gemini-helium-${v}` })) },
  { slug: 'gemini-4-hydrogen', name: 'Gemini Hydrogen', default: 'high',
    efforts: ['low', 'medium', 'high', 'xhigh'].map((v) => ({ value: v, slug: `gemini-4-hydrogen-${v}` })) },
  { slug: 'claude-opus-5-5', name: 'Claude Opus 5.5', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `claude-opus-5-5-${v}` })) },
  { slug: 'claude-sonnet-5-5', name: 'Claude Sonnet 5.5', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `claude-sonnet-5-5-${v}` })) },
]

export const CURSOR_FALLBACK: AgentModel[] = [
  { slug: 'auto', name: 'Auto', default: '', efforts: [] },
  { slug: 'composer-2.5', name: 'Composer 2.5', default: '', efforts: [] },
  { slug: 'claude-opus-5-6', name: 'Claude Opus 5.6', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `claude-opus-5-6-${v}` })) },
  { slug: 'claude-sonnet-5-6', name: 'Claude Sonnet 5.6', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `claude-sonnet-5-6-${v}` })) },
  { slug: 'gpt-6.3-astra', name: 'GPT-6.3 Astra', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `gpt-6.3-astra-${v}` })) },
  { slug: 'gemini-3.8-flash', name: 'Gemini 3.8 Flash', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `gemini-3.8-flash-${v}` })) },
  { slug: 'grok-4.7', name: 'Grok 4.7', default: 'high',
    efforts: ['low', 'medium', 'high'].map((v) => ({ value: v, slug: `grok-4.7-${v}` })) },
]

export const agentModelChoices = (list: AgentModel[]) =>
  list.map((m) => ({ value: m.slug, label: m.name, note: '' }))

export const agentEffortChoices = (m: AgentModel | undefined) =>
  (m?.efforts ?? []).map((e) => ({
    value: e.value,
    label: Object.hasOwn(LEVELS, e.value) ? t(LEVELS[e.value]) : e.value,
    note: '',
  }))

/** /model command for picking a model (keeping effort when supported) or changing effort on the current model. */
export function agentModelCommand(m: AgentModel, effort: string): string {
  const hit = m.efforts.find((e) => e.value === effort) ?? m.efforts.find((e) => e.value === m.default) ?? m.efforts[0]
  return `/model ${hit ? hit.slug : m.slug}`
}
