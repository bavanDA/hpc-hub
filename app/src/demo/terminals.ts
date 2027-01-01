// Demo data for the Terminals page: made-up tmux sessions, and a pretend command line (no PTY in a browser).
import type { Command, Link, Listing, TmuxSession } from '../types/terminals'

const now = Math.floor(Date.now() / 1000)
const PROJECT = '/mmfs1/project/mygroup/jdoe/heatwave'
let opened = 0

function session(name: string, fields: Partial<TmuxSession>): TmuxSession {
  return { name, kind: 'tmux', created: now - 600, attached: 0, label: '', color: '', command: 'bash', windows: 1,
    path: '/home/jdoe', remote: '', node: '', title: fields.label || name, agent: '', job: '', ...fields }
}

const listings: Record<string, Listing> = {
  wulver: {
    host: 'login01', has_tmux: true, homes: ['/home/jdoe'], nodes: { 123456: 'n0042' },
    sessions: [
      session('hpchub-claude-123456-3f2a9c1e', { label: 'Claude · heatwave', color: '#d97757', agent: 'claude',
        job: '123456', node: 'n0042', command: 'claude', created: now - 2400, attached: 1,
        remote: 'https://claude.ai/code/session_abc123', path: PROJECT }),
      session('hpchub-codex-123456-cd34ef56', { label: 'ChatGPT · paper-reading', color: '#10a37f', agent: 'codex',
        job: '123456', node: 'n0042', command: 'codex', created: now - 5400, path: '/home/jdoe/paper-reading' }),
      session('hpchub-agy-123456-9b1c77d2', { label: 'Antigravity · figures', color: '#4285f4', agent: 'agy',
        job: '123456', node: 'n0042', command: 'agy', created: now - 4000, path: `${PROJECT}/figures` }),
      session('hpchub-term-1231-091400', { label: 'Terminal 09:14', agent: 'term', node: 'n0042', command: 'python',
        created: now - 1500, path: PROJECT }),
    ],
  },
  yale: { host: 'bouchet1', has_tmux: true, homes: ['/home/jdoe'], nodes: {}, sessions: [] },
}

function scan({ text }: { text: string }): Link[] {
  const out: Link[] = []
  const tunnel = text.match(/https:\/\/vscode\.dev\/tunnel\/(\w+)\S*/)
  if (tunnel) out.push({ kind: 'tunnel', url: tunnel[0], code: '', host: '', port: 0, tunnel: tunnel[1] })
  const device = text.match(/https:\/\/github\.com\/login\/device/)
  const code = text.match(/\b[A-Z0-9]{4}-[A-Z0-9]{4}\b/)
  if (device) out.push({ kind: 'device-login', url: device[0], code: code?.[0] ?? '', host: '', port: 0 })
  const web = text.match(/http:\/\/(localhost|127\.0\.0\.1):(\d+)\S*/)
  if (web) out.push({ kind: 'local-web', url: web[0], code: '', host: web[1], port: Number(web[2]) })
  const page = text.replace(/https?:\/\/\S+/g, ' ').match(/[\w~./-]+\.html\b/)
  if (page) out.push({ kind: 'page', url: page[0], code: '', host: '', port: 0 })
  return out
}

function command({ session: name, node = '', new: spec }:
  { session?: string; node?: string; new?: { name: string; color: string; node: boolean } }): Command {
  if (name) return { argv: ['ssh', '-tt', 'jdoe@wulver', `tmux attach -t ${name}`], name, node }
  const fresh = `hpchub-term-demo-${now}-${++opened}`
  return { argv: ['ssh', '-tt', 'jdoe@wulver'], name: fresh, node: spec?.node ? 'n0042' : '', title: spec?.name,
    color: spec?.color }
}

export const answers: Record<string, unknown> = {
  'terminals.list': ({ cluster }: { cluster: string }) => {
    return (listings[cluster] ??= { host: cluster, has_tmux: true, homes: ['/home/jdoe'], nodes: {}, sessions: [] })
  },
  'terminals.command': command,
  'terminals.links': scan,
  'terminals.buffer': '',
  'terminals.page': '/home/jdoe/Downloads/HPC Hub/wulver/pages/design/index.html',
  'terminals.paste_file': ({ folder, name, path }: { folder: string; name?: string; path?: string }) =>
    `${folder || '/home/jdoe'}/tmp/pasted/${(name || path || '').split('/').pop()}`,
  'terminals.rename': { note: '' }, 'terminals.stop': ({ cluster, session: name }: { cluster: string; session: string }) => {
    const l = listings[cluster]
    if (l) l.sessions = l.sessions.filter((x) => x.name !== name)
    return { note: '' }
  },
}
