// Demo data for the tabs kept on a cluster (~/.hpc-hub/workspace.json): on Wulver, one research project with Claude,
// ChatGPT, Antigravity and a terminal open on n0042.
import type { KeptTab, Workspace } from '../components/terminals/workspace/types'
import type { Command } from '../types/terminals'
import { demoNode } from './clusters'

const now = Math.floor(Date.now() / 1000)
const PROJECT = '/mmfs1/project/mygroup/jdoe/heatwave'

const tab = (session: string, title: string, fields: Partial<KeptTab>): KeptTab =>
  ({ session, kind: 'tmux', title, color: '', node: 'n0042', job: '123456', folder: '/home/jdoe',
    state: 'live', ended: 0, ...fields })

const spaces: Record<string, Workspace> = {
  wulver: {
    tabs: [
      tab('hpchub-claude-123456-3f2a9c1e', 'Claude · heatwave', { color: '#d97757', folder: PROJECT }),
      tab('hpchub-codex-123456-cd34ef56', 'ChatGPT · paper-reading', { color: '#10a37f', folder: '/home/jdoe/paper-reading' }),
      tab('hpchub-agy-123456-9b1c77d2', 'Antigravity · figures', { color: '#4285f4', folder: `${PROJECT}/figures` }),
      tab('hpchub-term-1231-091400', 'Terminal 09:14', { folder: PROJECT }),
    ],
    jobs: {}, offered: [], last: '', by: '', updated: now - 600,
  },
}

const empty = (): Workspace => ({ tabs: [], jobs: {}, offered: [], last: '', by: '', updated: 0 })

/** As workspace.py's view: what Bring back offers (the gone chats and shells of the last dead job). */
function view(w: Workspace): Workspace {
  const gone = w.tabs.filter((x) => x.state === 'gone' && /^hpchub-(claude|codex|agy|cursor|term)-/.test(x.session))
  const ends = gone.map((x) => w.jobs[x.job]?.end ?? x.ended)
  const last = Math.max(0, ...ends)
  const offered = gone.filter((_, i) => ends[i] >= last - 3600).map((x) => x.session)
  return { ...w, offered, last: gone.find((x) => offered.includes(x.session))?.job ?? '' }
}

const space = (cluster: string) => (spaces[cluster] ??= empty())

let made = 0

export const answers: Record<string, unknown> = {
  'workspace.read': ({ cluster }: { cluster: string }) => view(space(cluster)),
  'workspace.change': ({ cluster, add = [], remove = [], by = '' }: { cluster: string
    add?: (Partial<KeptTab> & { session: string; replaces?: string })[]; remove?: string[]; by?: string }) => {
    const w = space(cluster)
    for (const a of add) {
      const k = tab(a.session, a.title ?? a.session, { color: a.color ?? '', node: a.node ?? '', job: '',
        folder: a.folder ?? '', state: 'live', ended: 0 })
      const at = w.tabs.findIndex((x) => x.session === a.session)
      const old = w.tabs.findIndex((x) => x.session === a.replaces)
      if (at >= 0) w.tabs[at] = { ...w.tabs[at], title: k.title, color: k.color, node: k.node || w.tabs[at].node }
      else if (old >= 0) w.tabs[old] = { ...k, folder: w.tabs[old].folder }
      else w.tabs.push(k)
    }
    w.tabs = w.tabs.filter((x) => !remove.includes(x.session))
    if (by) w.by = by
    return view(w)
  },
  'workspace.bring_back': ({ cluster, session }: { cluster: string; session: string }): Command => {
    const k = space(cluster).tabs.find((x) => x.session === session)
    if (!k) throw new Error(`HPC Hub has no tab ${session} kept on this cluster.`)
    const node = demoNode(cluster) || 'n0311'
    const agent = /^hpchub-(claude|codex|agy|cursor)-\d+-([0-9a-f]{8})$/.exec(session)
    const name = agent ? `hpchub-${agent[1]}-123777-${agent[2]}` : `hpchub-term-demo-${now}-${++made}`
    return { argv: ['ssh', '-tt', 'jdoe@wulver'], name, node, title: k.title, color: k.color }
  },
}
