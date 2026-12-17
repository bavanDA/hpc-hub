// Pure helpers for merging live model lists from the cluster CLI into an agent's options.
import type { AgentModel } from '../chat/agentModels'
import type { AgentOption } from '../../types/tools'

/** Pick the CLI `--model` slug for a grouped model (its default effort variant, else the first variant, else base slug). */
export function defaultModelSlug(m: AgentModel): string {
  const hit = m.efforts.find((e) => e.value === m.default) ?? m.efforts[0]
  return hit ? hit.slug : m.slug
}

/** Which RPC returns live models for an agent, or null for agents whose choices are static. */
export function liveModelsMethod(agentId: string): 'chat.agy_models' | 'chat.cursor_models' | null {
  if (agentId === 'agy') return 'chat.agy_models'
  if (agentId === 'cursor') return 'chat.cursor_models'
  return null
}

/** Replace the `model` option's choices with the live models returned by the cluster, preserving Default and any saved pick. */
export function mergeModelChoices<T extends AgentOption>(
  options: T[],
  models: AgentModel[],
  currentValue = '',
): T[] {
  if (!models.length) return options
  return options.map((o) => {
    if (o.key !== 'model') return o
    const first = o.choices[0]?.[0] === '' ? o.choices[0] : (['', 'Default'] as [string, string])
    const seen = new Set<string>([''])
    const choices: [string, string][] = [first]
    for (const m of models) {
      const slug = defaultModelSlug(m)
      if (!slug || seen.has(slug)) continue
      seen.add(slug)
      choices.push([slug, m.name])
    }
    if (currentValue && !seen.has(currentValue)) {
      const oldLabel = o.choices.find(([v]) => v === currentValue)?.[1] ?? currentValue
      choices.push([currentValue, oldLabel])
    }
    return { ...o, choices }
  })
}
