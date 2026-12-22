// Claude's sign-in (first start, or /login) shows its link and a box for the code, which only the terminal can work:
// the Chat view goes to the terminal by itself (2026-12-04 owner: "when user want to login, it won't switch from
// chat to terminal"). Once each time it shows: back in the chat while it is still open, you stay there.

const switched = new Set<string>()  // tabs sent to the terminal for the sign-in on screen now

/** Whether this tab's view goes to the terminal now. signingIn: the screen shows a sign-in; null: not read yet. */
export function goesToSignIn(tab: string, signingIn: boolean | null): boolean {
  if (signingIn === null) return false
  if (!signingIn) { switched.delete(tab); return false }
  if (switched.has(tab)) return false
  switched.add(tab)
  return true
}

/** The id of Claude's latest reply when it is Claude Code's own "sign in again" error (chat_view.py marks it, never
 * by its words), or null. Yours after it don't count: you may be trying again. */
export function needsLoginPrompt(agent: string, items: readonly { kind: string; id: string; signIn?: boolean }[]): string | null {
  if (agent !== 'claude') return null
  const last = items.findLast((it) => it.kind !== 'user')
  return last?.signIn ? last.id : null
}
