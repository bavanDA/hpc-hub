// Demo data for the tabs kept on a cluster (~/.hpc-hub/workspace.json): on Wulver, a Claude tab running on n0042,
// and from job 123400 on n0031, which ran out of time 25 minutes ago, a Claude chat, a ChatGPT chat and a shell that
// died with it, and "data prep", which finished by itself before. Saved last by another computer, so the tabs open
// with its note. ?nonode (no node yet): the cluster card offers Get one, and its window lists them under Bring back.
import type { KeptTab, Workspace } from '../components/terminals/workspace/types'
import type { Command } from '../types/terminals'
import { demoNode } from './clusters'

const now = Math.floor(Date.now() / 1000)
const THESIS = '/mmfs1/project/mygroup/jdoe/thesis'

const tab = (session: string, title: string, fields: Partial<KeptTab>): KeptTab =>
  ({ session, kind: 'tmux', title, color: '', node: 'n0031', job: '123400', folder: '/home/jdoe/survey',
    state: 'gone', ended: now - 1500, ...fields })

const spaces: Record<string, Workspace> = {
  wulver: {
    tabs: [
      tab('hpchub-claude-123456-3f2a9c1e', 'Claude · thesis', { color: '#d97757', node: 'n0042', job: '123456',
        folder: THESIS, state: 'live', ended: 0 }),
      tab('hpchub-claude-123400-ab12cd34', 'Claude · survey', { color: '#d97757' }),
      tab('hpchub-codex-123400-cd34ef56', 'ChatGPT · notes', { color: '#10a37f', folder: '/home/jdoe/notes' }),
      tab('hpchub-term-1201-090000', 'bootstrap', {}),
      tab('hpchub-term-1201-080000', 'data prep', { folder: '/home/jdoe/survey/data', state: 'ended',
        ended: now - 2700 }),
    ],
    jobs: { 123400: { state: 'TIMEOUT', end: now - 1500, cpus: 8, mem_gb: 32, time: '04:00:00', partition: 'general',
      node: 'n0031' } },
    offered: [], last: '', by: 'demo0other', updated: now - 600,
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
