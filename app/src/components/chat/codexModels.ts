// ChatGPT's Model and Effort menus, like Claude's (2026-12-01, the owner: "why is ChatGPT not like this"). The list is
// Codex's own (~/.codex/models_cache.json, chat.codex_models); one /model line changes both and no menu opens.
import { t, type TextKey } from '../../i18n'

export type CodexModel = { slug: string; name: string; note: string; default: string; efforts: { value: string; note: string }[] }

const LEVELS: Record<string, TextKey> = { minimal: 'terminals.chat.level.minimal', low: 'terminals.chat.level.low',
  medium: 'terminals.chat.level.medium', high: 'terminals.chat.level.high', xhigh: 'terminals.chat.level.xhigh',
  max: 'terminals.chat.level.max', ultra: 'terminals.chat.level.ultra',
  persistent: 'terminals.chat.level.persistent' }

/** The model the footer names, as its slug in the list; '' when the list doesn't have it. The footer may write a space
 *  where the list has a dash: "GPT-6.3 Astra" is "GPT-6.3-Astra". */
export function codexSlug(list: CodexModel[], shown: string | undefined): string {
  const plain = (s: string) => s.trim().toLowerCase().replace(/[\s-]+/g, '-')
  const now = plain(shown ?? '')
  if (!now) return ''
  return list.find((m) => plain(m.name) === now || plain(m.slug) === now)?.slug ?? ''
}

/** The level as the footer says it ("extra high") to the value /model takes ("xhigh"). */
export function effortValue(shown: string | undefined): string {
  const low = (shown ?? '').trim().toLowerCase()
  return low === 'extra high' ? 'xhigh' : low
}

/** The list, and before it the model in use when the list doesn't have it (a new one): its name still shows. */
export const modelChoices = (list: CodexModel[], now = '') => [
  ...(now && !list.some((m) => m.slug === now) ? [{ value: now, label: now, note: '' }] : []),
  ...list.map((m) => ({ value: m.slug, label: m.name, note: m.note }))]

export const effortChoices = (m: CodexModel | undefined) =>
  (m?.efforts ?? []).map((e) => ({ value: e.value, label: Object.hasOwn(LEVELS, e.value) ? t(LEVELS[e.value]) : e.value, note: e.note }))

/** Picking a model keeps the level when that model has it, else takes the model's own default. */
export function modelLine(m: CodexModel, effort: string): string {
  const keep = m.efforts.some((e) => e.value === effort) ? effort : m.default
  return keep ? `/model ${m.slug} --reasoning=${keep}` : `/model ${m.slug}`
}

export const effortLine = (effort: string) => `/model --reasoning=${effort}`
