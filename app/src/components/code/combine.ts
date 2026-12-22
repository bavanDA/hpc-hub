// Two people changed the same file: your changes on top of the cluster's version. Comparing only the two versions
// shows a co-author's new lines as lines you deleted, so the version you started from is needed too.
import type { OpenedFile } from '../../types/code'
import { editorText, matches } from './lineEnds'

type Side = { kept: boolean[]; added: string[][] }  // of the lines of the version both started from; added[i]: before it

function side(from: string[], to: string[]): Side {
  const kept: boolean[] = Array(from.length).fill(false)
  const added: string[][] = Array.from({ length: from.length + 1 }, () => [])
  let i = 0, j = 0
  for (const [x, y] of matches(from, to)) {
    added[i] = to.slice(j, y)
    kept[x] = true
    i = x + 1
    j = y + 1
  }
  added[i] = to.slice(j)
  return { kept, added }
}

/** theirs with what you changed from `from` to `mine`. A line both changed is there twice, theirs first: nothing
 *  either of you wrote is left out. */
export function combine(from: string, mine: string, theirs: string): string {
  if (mine === from || mine === theirs) return theirs
  if (theirs === from) return mine
  const lines = editorText(from).split('\n')
  const me = side(lines, editorText(mine).split('\n')), them = side(lines, editorText(theirs).split('\n'))
  const out: string[] = []
  for (let i = 0; i <= lines.length; i++) {
    const a = them.added[i], b = me.added[i]
    for (const line of a) out.push(line)
    if (a.join('\n') !== b.join('\n') || a.length !== b.length) for (const line of b) out.push(line)
    if (i < lines.length && me.kept[i] && them.kept[i]) out.push(lines[i])
  }
  return out.join('\n')
}

const bytes = (text: string, eol: OpenedFile['eol']) => eol === 'crlf' ? text.replace(/\n/g, '\r\n') : text

/** Of the texts you sent without getting an answer, the one the cluster has: that save did arrive. */
export const arrived = (sent: string[], eol: OpenedFile['eol'], there: OpenedFile): string | undefined =>
  there.lossy ? undefined : sent.find((text) => bytes(text, eol) === bytes(there.text, there.eol))
