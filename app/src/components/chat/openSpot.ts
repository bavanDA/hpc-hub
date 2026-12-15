// A path in the agent's reply, clicked: only now is the cluster asked whether it is a file, a folder or nothing.
import type { Go } from '../../nav'
import { t } from '../../i18n'
import { call } from '../../rpc'
import type { FileState } from '../../types/code'
import { resolve, type Spot } from './paths'

/** ~/a.html as /home/jdoe/a.html; as it was if the cluster can't say. */
const whole = (cluster: string, path: string) => call<string>('files.real_path', { cluster, path }).catch(() => path)

/** Opens what a path points at in Code: a file in a tab (at its line), a folder as the tree; nothing there: says so.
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
  if (file && view) return view(path.startsWith('~') ? await whole(cluster, path) : path)
  if (file) return go('code', { cluster, path, ...(s.line ? { line: String(s.line) } : {}) })
  try {
    await call('files.list', { cluster, path })
    go('code', { cluster, folder: path })
  } catch {  // quiet: rpc.ts keeps the failed call, and the reply says nothing is there
    say(t('terminals.chat.openSpot.nothingAt', { path }))
  }
}
