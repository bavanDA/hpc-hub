// Demo data for the cluster card's Tools: Wulver is set up, Yale is half way, others start fresh. Made-up people.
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
    agents: ['claude', 'codex', 'agy', 'cursor'].map((id) => agent(id, 'no')) }
}

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))
const get = (cluster: string) => (state[cluster] ??= fresh(cluster))
const find = (cluster: string, id: string) => get(cluster).agents.find((a) => a.id === id)!
let polls = 0

export const answers = {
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
