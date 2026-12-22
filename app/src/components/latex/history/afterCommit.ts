/** How a commit ended: made, nothing left to commit but files builds made (they come along to the other branch), or failed. */
export type CommitEnd = 'made' | 'nothing left' | 'failed'

/** The branch to switch to once you have committed ("Commit first"). It waits for one commit only, however that one
 *  ends, so a later commit about something else never switches branches. */
export function afterCommit() {
  let waiting: string | null = null
  return {
    wait: (target: string) => { waiting = target },
    /** The branch to switch to now, or null. */
    ended: (how: CommitEnd): string | null => {
      const target = waiting
      waiting = null
      return how === 'failed' ? null : target
    },
  }
}
