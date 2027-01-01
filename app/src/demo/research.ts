// Demo data for the cluster card's Tools: Wulver is set up, Yale is half way, others start fresh. Made-up people.
import type { Work, WorkKind } from '../components/research/work'
import type { AgentTool, Research } from '../types/research'

const LAYOUT: Record<string, AgentTool['layout']> = {
  claude: { program: ['~/.local/bin/claude', '~/.local/share/claude', '~/.cache/claude', '~/.local/state/claude',
    '~/.claude/downloads'], signin: ['~/.claude/.credentials.json'], chats: '~/.claude/projects', logout: '',
  stays: 'Settings, memory, skills, plugins and prompt history: the rest of ~/.claude, and ~/.claude.json' },
  codex: { program: ['~/.local/bin/codex', '~/.codex/packages'], signin: ['~/.codex/auth.json'],
    chats: '~/.codex/sessions', logout: 'codex logout',
    stays: 'Settings, memories, skills and prompt history: the rest of ~/.codex' },
  agy: { program: ['~/.local/bin/agy', '~/.gemini/antigravity-cli/bin', '~/.gemini/antigravity-cli/updater',
    '~/.cache/antigravity'], signin: ['~/.gemini/antigravity-cli/antigravity-oauth-token'],
  chats: '~/.gemini/antigravity-cli/conversations', logout: '',
  stays: "Settings, knowledge and prompt history: the rest of ~/.gemini/antigravity-cli. And the Antigravity editor's own files: ~/.gemini/antigravity, ~/.antigravity-server" },
  cursor: { program: ['~/.local/bin/cursor-agent', '~/.local/bin/agent', '~/.local/share/cursor-agent'],
    signin: ['~/.config/cursor/auth.json'], chats: '~/.cursor', logout: 'cursor-agent logout',
    stays: 'Settings and skills: the rest of ~/.cursor' },
}
const NAMES: Record<string, [string, string]> = { claude: ['Claude', 'claude'], codex: ['ChatGPT', 'codex'],
  agy: ['Antigravity', 'agy'], cursor: ['Cursor', 'cursor-agent'] }

// The newest versions, as tools.research finds them: a row that is older offers its update
const NEWEST: Record<string, string> = { claude: '2.1.348', codex: '0.178.0', agy: '1.5.20', cursor: '2026.12.15' }
const older = (have: string, newest: string) => (have && newest && have.localeCompare(newest, undefined, { numeric: true }) < 0 ? newest : '')

function agent(id: string, state: 'in' | 'out' | 'no', version = '', chats = 0): AgentTool {
  const installed = state !== 'no'
  return { id, name: NAMES[id][0], command: NAMES[id][1], installed, native: installed, version,
    update: older(version, NEWEST[id]),
    signed_in: state === 'in', chats, can_uninstall: installed, can_sign_out: state === 'in', layout: LAYOUT[id] }
}

const state: Record<string, Research> = {}

function fresh(cluster: string): Research {
  const base = { cluster, name: cluster, checked: 0, arch: 'x86_64' }
  if (cluster === 'wulver') return { ...base, name: 'Wulver (NJIT)',
    gh: { installed: true, path: '/home/jdoe/.local/bin/gh', version: '2.96.0', signed_in: true, user: 'jdoe',
      host: 'github.com', update: '' },
    git: { name: 'Jane Doe', email: '1234567+jdoe@users.noreply.github.com', installed: true },
    lean: { installed: true, version: '4.36.0', elan: '4.2.4', toolchain: 'leanprover/lean4:v4.36.0' },
    uv: { installed: false, version: '', update: '' },
    conda: { found: ['micromamba 2.8.1'], home: '~/micromamba', modules: ['Miniforge3'] },
    agents: [agent('claude', 'in', '2.1.333', 128), agent('codex', 'in', '0.172.0', 46), agent('agy', 'in', '1.5.20', 12),
      agent('cursor', 'in', '2026.11.22', 9)] }
  if (cluster === 'yale') return { ...base, name: 'Yale Bouchet',
    gh: { installed: true, path: '/home/jdoe/.local/bin/gh', version: '2.88.1', signed_in: false, user: '',
      host: 'github.com', update: '2.96.0' },
    git: { name: 'Jane Doe', email: '', installed: true },
    lean: { installed: false, version: '', elan: '', toolchain: '' },
    uv: { installed: true, version: '0.11.4', update: '0.11.6' },
    conda: { found: ['conda 25.9.1'], home: '', modules: ['miniconda'] },
    agents: [agent('claude', 'in', '2.1.330', 31), agent('codex', 'out', '0.168.2', 4), agent('agy', 'no'),
      agent('cursor', 'out', '2026.11.05')] }
  return { ...base, gh: { installed: false, path: '', version: '', signed_in: false, user: '', host: 'github.com', update: '' },
    git: { name: '', email: '', installed: true }, lean: { installed: false, version: '', elan: '', toolchain: '' },
    uv: { installed: false, version: '', update: '' }, conda: { found: [], home: '', modules: ['anaconda3'] },
    agents: [agent('claude', 'in', NEWEST.claude, 5), agent('codex', 'no'), agent('agy', 'no'), agent('cursor', 'no')] }
}

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))
const get = (cluster: string) => (state[cluster] ??= fresh(cluster))
const find = (cluster: string, id: string) => get(cluster).agents.find((a) => a.id === id)!
/** The start window asks the same list the Tools window shows. */
export const agentInstalled = (cluster: string, id: string) => find(cluster, id).installed
let polls = 0

// An install, update or sign-in as the cluster would report it. Install goes on to the sign-in, for what has one.
type Job = Work & { at: number }
const jobs: Record<string, Job> = {}
const jobOf = (p: { cluster: string; tool: string }) => jobs[`${p.cluster}/${p.tool}`]
const PASTE = ['claude', 'agy']  // these show a code in the browser; the others show it here
const LATEST: Record<string, string> = { ...NEWEST, gh: '2.96.0', uv: '0.11.6', lean: '4.36.0' }
const STEPS = ['Looking for the newest version', 'Downloading', 'Checking the download: ok', 'Copying to ~/.local/bin', 'Done']

function finish(cluster: string, tool: string, kind: WorkKind) {
  const d = get(cluster)
  const row = tool === 'gh' ? d.gh : tool === 'uv' ? d.uv : tool === 'lean' ? d.lean : find(cluster, tool)
  if (kind === 'install' || kind === 'update') Object.assign(row, { installed: true, version: LATEST[tool], update: '' })
  if (tool === 'lean' || tool === 'uv') return
  const on = kind === 'signin' ? true : kind === 'signout' ? false : (row as unknown as { signed_in: boolean }).signed_in
  Object.assign(row, { signed_in: on }, tool === 'gh' ? { user: on ? 'jdoe' : '' } : { can_sign_out: on, can_uninstall: true, native: true })
}

function progress({ cluster, tool }: { cluster: string; tool: string }): Work {
  const j = jobOf({ cluster, tool })
  if (j.step === 'signin') {
    if (j.waiting && Date.now() - j.at > 2500) { finish(cluster, tool, 'signin'); j.step = 'done' }
    return { ...j }
  }
  if (j.step === 'done') return { ...j }
  const long = j.kind === 'signout' ? 900 : j.kind === 'signin' ? 700 : 4500
  j.percent = Math.min(100, Math.round((Date.now() - j.at) / long * 100))
  if (j.kind === 'install' || j.kind === 'update') j.lines = STEPS.slice(0, 1 + Math.floor(j.percent / 25))
  if (j.percent < 100) return { ...j }
  if (j.kind !== 'signin') finish(cluster, tool, j.kind)
  const d = get(cluster)
  const asks = j.kind === 'signin' || (j.kind === 'install' && tool !== 'lean' && tool !== 'uv'
    && !(tool === 'gh' ? d.gh : find(cluster, tool)).signed_in)
  if (asks) Object.assign(j, { kind: 'signin', step: 'signin', paste: PASTE.includes(tool), code: PASTE.includes(tool) ? '' : 'KX7P-2MQD', url: 'https://example.com/sign-in', waiting: false })
  else j.step = 'done'
  return { ...j }
}

export const answers = {
  'tools.work_start': ({ cluster, tool, kind }: { cluster: string; tool: string; kind: WorkKind }) => {
    jobs[`${cluster}/${tool}`] = { kind, step: 'run', percent: 0, lines: [], url: '', code: '', paste: false, waiting: false, error: '', at: Date.now() }
    return {}
  },
  'tools.work': progress,
  'tools.work_cancel': {},
  // no real page is opened: the demo acts as if you signed in there
  'tools.work_opened': (p: { cluster: string; tool: string }) => {
    const j = jobOf(p)
    if (!j.paste) Object.assign(j, { waiting: true, at: Date.now() })
    return {}
  },
  'tools.work_code': (p: { cluster: string; tool: string; code: string }) => {
    finish(p.cluster, p.tool, 'signin')
    jobOf(p).step = 'done'
    return {}
  },
  'tools.research': async ({ cluster }: { cluster: string }) => {
    await wait(700)
    return { ...get(cluster), checked: Math.floor(Date.now() / 1000) }
  },
  'tools.gh_install': async ({ cluster }: { cluster: string }) => {
    await wait(1500)
    Object.assign(get(cluster).gh, { installed: true, version: '2.96.0', path: '/home/jdoe/.local/bin/gh' })
    return { version: '2.96.0', path_added: false }
  },
  'tools.gh_login_start': async () => { await wait(600); polls = 0; return { code: '8F3A-2C1D', url: 'https://github.com/login/device' } },
  // ?gh=wait keeps the sign-in waiting (for screenshots)
  'tools.gh_login_poll': ({ cluster }: { cluster: string }) => {
    if (++polls < 3 || new URLSearchParams(location.search).get('gh') === 'wait') return { state: 'waiting' }
    Object.assign(get(cluster).gh, { signed_in: true, user: 'jdoe' })
    return { state: 'done', user: 'jdoe' }
  },
  'tools.gh_login_cancel': {},
  'tools.gh_token': async ({ cluster, token }: { cluster: string; token: string }) => {
    await wait(900)
    if (!token.startsWith('github_pat_good')) throw new Error('GitHub did not accept this token. Check that you copied all of it and that it hasn\'t expired')
    Object.assign(get(cluster).gh, { signed_in: true, user: 'jdoe' })
    return { user: 'jdoe' }
  },
  'tools.gh_signout': ({ cluster }: { cluster: string }) => { Object.assign(get(cluster).gh, { signed_in: false, user: '' }); return {} },
  'tools.git_suggest': { name: 'Jane Doe', email: '1234567+jdoe@users.noreply.github.com', login: 'jdoe' },
  'tools.git_identity': ({ cluster, name, email }: { cluster: string; name: string; email: string }) => {
    Object.assign(get(cluster).git, { name, email })
    return { name, email }
  },
  'tools.agent_update': ({ cluster, agent: id }: { cluster: string; agent: string }) => {
    const a = find(cluster, id)
    Object.assign(a, { version: a.update || a.version, update: '' })
    return { argv: ['bash', '-c', `echo Updating ${a.name}`], name: `hpchub-install-update-${id}`, node: '',
      title: `Update ${a.name}`, color: '' }
  },
  'tools.tool_update': ({ cluster, tool }: { cluster: string; tool: 'gh' | 'uv' }) => {
    const row = get(cluster)[tool]
    Object.assign(row, { version: row.update || row.version, update: '' })
    return { argv: ['bash', '-c', `echo Updating ${tool}`], name: `hpchub-install-update-${tool}`, node: '',
      title: `Update ${tool === 'gh' ? 'GitHub CLI' : 'uv'}`, color: '' }
  },
  'tools.tool_install': ({ tool }: { tool: string }) => ({ argv: ['bash', '-c', `echo Installing ${tool}`],
    name: `hpchub-install-${tool}`, node: '', title: `Install ${tool === 'lean' ? 'Lean' : 'uv'}`, color: '' }),
  'tools.agent_signout': ({ cluster, agent: id }: { cluster: string; agent: string }) => {
    Object.assign(find(cluster, id), { signed_in: false, can_sign_out: false })
    return { removed: LAYOUT[id].signin, kept: [] }
  },
  'tools.agent_uninstall': async ({ cluster, agent: id, signin }: { cluster: string; agent: string; signin: boolean }) => {
    await wait(800)
    const a = find(cluster, id)
    Object.assign(a, { installed: false, native: false, can_uninstall: false, version: '',
      ...(signin ? { signed_in: false, can_sign_out: false } : {}) })
    return { removed: [...LAYOUT[id].program, ...(signin ? LAYOUT[id].signin : [])], kept: [] }
  },
}
