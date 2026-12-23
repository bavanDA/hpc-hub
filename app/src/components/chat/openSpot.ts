// A path in the agent's reply, clicked: only now is the cluster asked whether it is a file, a folder or nothing.
import type { Go } from '../../nav'
import { t } from '../../i18n'
import { call } from '../../rpc'
import { dropEnd } from '../../text'
import type { FileState, FoundFile } from '../../types/code'
import { resolve, type Spot } from './paths'

/** ~/a.html as /home/jdoe/a.html; as it was if the cluster can't say. */
const whole = (cluster: string, path: string) => call<string>('files.real_path', { cluster, path }).catch(() => path)

const relSuffix = (raw: string) => dropEnd(raw.replace(/^(\.\/)+/, ''), /\//)

/** Pick the best matching file from code.find_files for a relative path like "main.tex" or "paper/main.tex". */
export function matchFoundFile(files: FoundFile[], rawPath: string): string | null {
  const rel = relSuffix(rawPath)
  if (!rel) return null
  const suffix = `/${rel}`
  const hits = files.filter((f) => f.path === rel || f.path.endsWith(suffix))
  if (!hits.length) return null
  hits.sort((a, b) => a.path.split('/').length - b.path.split('/').length || a.path.length - b.path.length)
  return hits[0].path
}

/** Opens what a path points at in Code: a file in a tab (at its line), a folder as the tree; if a relative path
 * isn't directly in cwd (e.g. "main.tex" inside "paper/main.tex"), searches under cwd before giving up.
 * view: a file goes to the file viewer instead, by its whole path (~ worked out: the viewer reads it as it is). */
export async function openSpot(cluster: string, cwd: string, s: Spot, go: Go, say: (text: string) => void,
  view?: (path: string) => void) {
  const path = resolve(s.path, cwd)
  let file: boolean
  try {
    file = !!(await call<FileState[]>('code.stat', { cluster, paths: [path] }))[0]?.exists
  } catch (e) {
    say((e as Error).message)
    return
  }
  const openFile = async (target: string) => {
    if (view) return view(target.startsWith('~') ? await whole(cluster, target) : target)
    return go('code', { cluster, path: target, ...(s.line ? { line: String(s.line) } : {}) })
  }
  if (file) return openFile(path)
  try {
    await call('files.list', { cluster, path })
    go('code', { cluster, folder: path })
    return
  } catch {  // quiet: not a folder at the exact path; if relative, search under cwd next
  }
  const isRelative = !s.path.startsWith('/') && s.path !== '~' && !s.path.startsWith('~/') && !s.path.startsWith('..')
  if (isRelative && cwd) {
    const name = relSuffix(s.path).split('/').pop() ?? ''
    if (name) {
      try {
        const found = await call<FoundFile[]>('code.find_files', { cluster, root: cwd, query: name })
        const hit = matchFoundFile(found, s.path)
        if (hit) return openFile(hit)
      } catch {  // quiet: fallback search failed; report the original missing path below
      }
    }
  }
  say(t('terminals.chat.openSpot.nothingAt', { path }))
}
