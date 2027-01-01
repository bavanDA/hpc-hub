// Demo data for VS Code, the agents and Ask all: made-up chats, a VS Code job, pretend command lines.
import { failure } from '../rpc'
import type { Profile } from '../types/clusters'
import { demoCluster } from './clusters'
import { agentInstalled } from './research'
import type { AgentInfo, Chat, Chats, KeyState, Opened, Started, ToolSetup, VsFound, VsStarted, VsStatus } from '../types/tools'

const now = Math.floor(Date.now() / 1000)
const profile: Profile = { cpus: 4, mem_gb: 16, time: '04:00:00', partition: 'general', account: 'mygroup', qos: '',
  gpus: 0 }
const EFFORT: [string, string][] = [['', 'Low (default)'], ['low', 'Low'], ['medium', 'Medium'], ['high', 'High'],
  ['xhigh', 'Extra high'], ['max', 'Max']]

function agent(id: string, name: string, command: string, remote: [string, string],
  options: AgentInfo['options']): AgentInfo {
  return { id, name, remote_label: remote[0], remote_hint: remote[1], options, profile,
    settings: { command, workdir: '~/heatwave', new_node: false, remote: false,
      ...Object.fromEntries(options.map((o) => [o.key, ''])) } }
}

const AGENTS: AgentInfo[] = [
  agent('claude', 'Claude', 'claude', ['Remote control', 'Use this session from claude.ai/code or the Claude app'], [
    { key: 'model', label: 'Model',
      choices: [['', 'Opus 5.6 (default)'], ['fable', 'Fable'], ['opus', 'Opus 5.6'], ['sonnet', 'Sonnet 5.6'], ['haiku', 'Haiku 5.5']] },
    { key: 'mode', label: 'Permission mode', choices: [['', 'Auto (default)'], ['manual', 'Ask before changes'], ['acceptEdits', 'Accept edits'],
      ['plan', 'Plan only'], ['dontAsk', "Don't ask"]] },
    { key: 'effort', label: 'Effort', choices: EFFORT }]),
  agent('codex', 'ChatGPT', 'codex', ['ChatGPT remote', 'Use this session from the ChatGPT app, one session at a time'], [
    { key: 'sandbox', label: 'Sandbox', choices: [['', 'Write in the folder (default)'], ['read-only', 'Read only'],
      ['workspace-write', 'Write in the folder']] },
    { key: 'effort', label: 'Reasoning effort', choices: EFFORT.slice(0, 5) }]),
  agent('agy', 'Antigravity', 'agy', ['Remote control', 'Use this session from Antigravity on another device'], [
    { key: 'mode', label: 'Mode', choices: [['', 'Ask first (default)'], ['accept-edits', 'Accept edits'], ['auto', 'Auto']] }]),
  agent('cursor', 'Cursor', 'cursor-agent', ['', ''], [
    { key: 'model', label: 'Model', choices: [['', 'Auto (default)'], ['auto', 'Auto']] }]),
]

function setup({ cluster }: { cluster: string }): ToolSetup {
  const wulver = cluster === 'wulver'
  const c = demoCluster(cluster)
  const v = c?.vscode
  return { id: cluster, name: c?.name ?? cluster, connected: true, node: wulver ? 'n0042' : '',
    job: wulver ? '123456' : '', profile,
    vscode: { workdir: v?.workdir ?? '~', open_in: v?.open_in ?? 'desktop', open_links: v?.open_links ?? true,
      ask: v?.ask ?? true, profile: v ? { ...v.compute } : { ...profile, cpus: 2, mem_gb: 8, time: '08:00:00' } },
    agents: AGENTS }
}

function chat(id: string, name: string, cwd: string, hoursAgo: number, size: number): Chat {
  return { id, name, cwd, title: name, first: name, last: '', mtime: now - hoursAgo * 3600, size }
}

const CHATS: Chat[] = [
  chat('a1b2c3d4-0001', 'Plan the 10-day heat wave model', '/home/jdoe/heatwave', 1, 1_250_000),
  chat('a1b2c3d4-0002', 'Speed up the ERA5 data loader', '/home/jdoe/heatwave/src', 20, 3_400_000),
  chat('a1b2c3d4-0003', 'Write the methods section', '/home/jdoe/heatwave/paper', 50, 820_000),
  chat('a1b2c3d4-0004', 'Why does sbatch reject my job', '/home/jdoe', 200, 96_000),
  chat('a1b2c3d4-0005', 'Port train.py to the new cluster', '/project/mygroup/abc123', 900, 2_100_000),
]

function chats({ folder = '' }: { folder?: string }): Chats {
  const top = folder.replace(/^~/, '/home/jdoe').replace(/\/+$/, '')
  return { home: '/home/jdoe', chats: top ? CHATS.filter((c) => c.cwd === top || c.cwd.startsWith(top + '/')) : CHATS }
}

function started(name: string, title: string, color: string, out?: string): Started {
  return { argv: ['ssh', '-tt', 'jdoe@wulver'], name, node: 'n0042', title, color, out }
}

function vscodeStart({ folder, target, job, replace_job }:
  { folder: string; target: 'desktop' | 'browser'; job?: string; replace_job?: boolean }): VsStarted {
  const where = folder.replace(/^~/, '/home/jdoe')
  const id = job && !replace_job ? job : '123999'
  return { folder: where, target, job: id, submitted: id === job ? undefined : id, follow: follow(id) }
}

const follow = (id: string) => ({ argv: ['ssh', '-tt', 'jdoe@wulver'], job: id,
  title: `VS Code · Wulver (NJIT) · job ${id}`, color: '#3584e4' })

// A new demo job walks through every step: the queue, starting, the GitHub code, installing, running
const born = new Map<string, number>()
function vscodeStatus({ job }: { job: string }): VsStatus {
  if (!born.has(job)) born.set(job, Date.now())
  const age = job === '123500' ? 999 : (Date.now() - born.get(job)!) / 1000
  if (job !== '123500' && new URLSearchParams(location.search).has('vsstuck')) {  // ?vsstuck: one that can't start
    const why = "Job's QOS not permitted to use this partition (debug allows debug not low)"
    return { job, phase: 'queued', state: 'PENDING', node: '', reason: why, start: '', tunnel: '', url: '', home: '',
      device: null, installing: false, server: false, web: '', stuck: true,
      problem: `This job can't start with this queue and priority. Slurm says: ${why}.`,
      tail: [], follow: follow(job) }
  }
  const phase = age < 6 ? 'queued' : age < 10 ? 'starting' : age < 22 ? 'login' : 'ready'
  const ready = phase === 'ready'
  return { job, phase, state: age < 6 ? 'PENDING' : 'RUNNING', node: age < 6 ? '' : 'n0111',
    reason: age < 6 ? 'Priority' : '', start: age < 6 ? new Date(Date.now() + 120000).toISOString() : '',
    tunnel: ready ? 'n0111' : '', url: ready ? 'https://vscode.dev/tunnel/n0111/home/jdoe' : '', home: '/home/jdoe',
    device: phase === 'login' ? { url: 'https://github.com/login/device', code: 'AB12-CD34' } : null,
    installing: ready && age < 32, server: age >= 32, web: '', problem: '', stuck: false, tail: [],
    follow: follow(job) }
}

// The API key on this computer: none at first, then one tab that uses it
let keySaved = false
let keyTabs: KeyState['tabs'] = []
const keyState = (): KeyState => ({ saved: keySaved, store: 'gnome-keyring', tabs: keyTabs })
const keyAnswers = {
  'agent_keys.state': keyState,
  'agent_keys.save': ({ key }: { key: string }) => {
    if (!key.startsWith('sk-ant-')) throw failure('This does not look like an Anthropic API key. It starts with sk-ant-.')
    keySaved = true
    keyTabs = [{ cluster: 'wulver', tab: 'hpchub-claude-123456-a1b2c3d4', title: 'Claude · heatwave', spent: 0.42,
      dollars: 5, ends: now + 6 * 3600, over: '' }]
    return keyState()
  },
  'agent_keys.forget': () => { keySaved = false; keyTabs = []; return keyState() },
  'agent_keys.stop': ({ tab }: { tab: string }) => { keyTabs = keyTabs.filter((x) => x.tab !== tab); return keyState() },
}

export const answers: Record<string, unknown> = {
  ...keyAnswers,
  'tools.setup': setup,
  'tools.chats': chats,
  'tools.chats_cached': () => null,
  'tools.installed': ['claude', 'codex', 'cursor'],
  'tools.vscode_find': ({ cluster }: { cluster: string }): VsFound => cluster === 'wulver'
    ? { job: { id: '123500', node: 'n0043', name: 'hpc-hub-vscode', resources: '2 cores · 8G · 1:12:40 of 8:00:00' },
      tunnel: '' }
    : { job: null, tunnel: '' },
  'tools.vscode_start': vscodeStart,
  'tools.vscode_status': vscodeStatus,
  'tools.vscode_stop': null,
  'tools.vscode_open': ({ tunnel, folder }: { tunnel: string; folder: string }): Opened =>
    ({ app: false, url: `https://vscode.dev/tunnel/${tunnel}${folder}`, missing: false }),
  'tools.forward': 'http://127.0.0.1:50123/',
  'tools.agent_start': ({ cluster, agent, folder, label }: { cluster: string; agent: string; folder: string; label?: string }) => {
    const a = AGENTS.find((x) => x.id === agent)!
    if (!agentInstalled(cluster, agent)) throw failure(`${a.name} isn't installed on ${demoCluster(cluster)?.name ?? cluster}`, 'not-installed')
    const colors: Record<string, string> = { claude: '#d97757', codex: '#10a37f', agy: '#4285f4', cursor: '#8b8b8b' }
    return started(`hpchub-${agent}-123456-${now}`, `${a.name} · ${label || folder.split('/').pop() || folder}`,
      colors[agent])
  },
  'latex.gh_sign_in': () => started(`hpchub-gh-${now}`, 'Sign in to GitHub', ''),
  // named by its folder, as the backend names it (the prompt stays off the tab's command line)
  'tools.ask_start': ({ folder, out }: { folder: string; out: string }) =>
    started(`hpchub-ask-123456-${now}`, `Ask all · ${folder.replace(/\/+$/, '').split('/').pop() || folder}`,
      '#9141ac', out),
}
