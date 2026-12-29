import type { PushWhere } from '../../../../types/history'

/** The two branches of a push-where error; null for any other error. */
export function pushWhere(kind?: string, details?: unknown): PushWhere | null {
  if (kind !== 'push-where' || !details || typeof details !== 'object') return null
  const { branch, target } = details as Record<string, unknown>
  return typeof branch === 'string' && typeof target === 'string' ? { branch, target } : null
}
