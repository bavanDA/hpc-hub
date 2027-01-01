// Demo data for the Clusters page. Actions change this state over a few seconds, the page polls it.
import {
  summary, type AgentSettings, type Cluster, type KeySetup, type Limits, type Logins, type Maintenance, type Profile, type Session,
  type SettingsInfo, type State, type VsCode,
} from '../types/clusters'
import type { Gpu } from '../components/clusters/gpus'

const KEPT = ['Your SSH keys and known hosts (~/.ssh)', 'Your files and jobs on the clusters']
const BACKUP = { made: 1795000000, version: '0.2.7', files: ['app.toml', 'clusters.toml', 'projects.toml'],
  clusters: ['Wulver (NJIT)', 'Yale Bouchet'], logins: ['wulver (SSH)', 'wulver (VPN)'], globus: true }

type Step = [number, Partial<Session> & { state: State }, string?]
const summaryOf = (c: Cluster) => summary(c.profile)

const profile: Profile = { cpus: 4, mem_gb: 16, time: '04:00:00', partition: 'general', account: '', qos: '', gpus: 0,
  extra_args: '' }
const vpn = { protocol: 'anyconnect', useragent: 'AnyConnect Linux_64 4.10.07061', authgroup: '', split_tunnel: true,
  domains: '', routes: '', browser: '' }
const vscode = (compute: Partial<Profile>): VsCode => ({ command: 'code tunnel --accept-server-license-terms',
  setup: 'module load VSCode', workdir: '~', open_links: true, open_in: 'desktop',
  compute: { ...profile, cpus: 2, mem_gb: 8, time: '08:00:00', ...compute } })
const agent = (command: string): AgentSettings => ({ command, workdir: '~', new_node: false, remote: false,
  model: '', mode: '', effort: '', sandbox: '', approval: '' })
const agents = { claude: { ...agent('claude'), model: 'opus', remote: true }, codex: agent('codex'),
  agy: agent('agy'), cursor: agent('cursor-agent') }
const clusters: Cluster[] = [
  { id: 'wulver', name: 'Wulver (NJIT)', short: 'Wulver', org: 'NJIT', username_label: 'UCID', password_only: true, host: 'wulver.njit.edu', port: 22,
    duo_answer: 'push', second_factor: 'duo',
    request_node_on_connect: true,
    reuse_running_job: true, vpn: { ...vpn, enabled: true, gateway: 'vpn.njit.edu', same_login_as_ssh: true,
      domains: 'njit.edu', routes: '128.235.0.0/16' }, profile,
    vscode: vscode({ cpus: 16, mem_gb: 64, time: '12:00:00', qos: 'standard' }), ...agents },
  { id: 'yale', name: 'Yale Bouchet', short: 'Yale', org: 'Yale', host: 'bouchet.ycrc.yale.edu', port: 22, duo_answer: 'push',
    username_label: 'NetID', key_page: 'https://sshkeys.ycrc.yale.edu/',
    key_page_note: 'That page only loads on campus or on the VPN.',
    key_help: 'https://docs.ycrc.yale.edu/clusters-at-yale/access/ssh/',
    second_factor: 'duo', request_node_on_connect: true, reuse_running_job: true,
    vpn: { ...vpn, enabled: true, gateway: 'access.yale.edu', same_login_as_ssh: false, authgroup: 'Default',
      domains: 'yale.edu', routes: '130.132.0.0/16 128.36.0.0/16', browser: 'Uni' },
    profile: { ...profile, cpus: 2, partition: 'day' }, vscode: vscode({ partition: 'devel' }), ...agents },
  { id: 'sdsc', name: 'SDSC Expanse', short: 'SDSC', org: 'SDSC', username_label: 'ACCESS username', host: 'login.expanse.sdsc.edu', port: 22, duo_answer: 'push',
    key_login: true,  // as the real one: the phone gets a key of its own
    second_factor: 'code', portal: 'https://portal.expanse.sdsc.edu', code_setup: 'https://passive.sdsc.edu',
    request_node_on_connect: true, reuse_running_job: true,
    vpn: { ...vpn, enabled: false, gateway: '', same_login_as_ssh: true },
    profile: { ...profile, cpus: 2, partition: 'shared' }, vscode: vscode({ partition: 'shared' }), ...agents },
  { id: 'delta', name: 'NCSA Delta', short: 'Delta', org: 'NCSA', username_label: 'NCSA username', password_only: true,
    host: 'login.delta.ncsa.illinois.edu', port: 22, duo_answer: 'push', second_factor: 'duo',
    request_node_on_connect: true, reuse_running_job: true, vpn: { ...vpn, enabled: false, gateway: '', same_login_as_ssh: true },
    profile: { ...profile, partition: 'cpu' }, vscode: vscode({ cpus: 4, mem_gb: 16, partition: 'cpu' }), ...agents },
  // a server of your own, added with Add a server: no VPN, no Duo, no Slurm (?noserver: not there)
  ...(typeof location !== 'undefined' && new URLSearchParams(location.search).has('noserver') ? [] : [demoServer({
    id: 'srv-lab-server', name: 'Lab server', host: 'lab.example.edu', port: 22, slurm: false,
    machine: { os: 'Ubuntu 24.04', cores: 32, mem_gb: 125, gpus: ['NVIDIA A100', 'NVIDIA A100'], hostname: 'lab' } })]),
]

const SHIPPED = structuredClone(clusters)  // what Reset puts back

/** A server as servers.add answers with it. */
export function demoServer(c: Pick<Cluster, 'id' | 'name' | 'host' | 'port' | 'slurm' | 'machine'>): Cluster {
  return { ...c, kind: 'server', request_node_on_connect: false, reuse_running_job: false,
    vpn: { ...vpn, enabled: false, gateway: '' }, profile, ...agents }
}

const DEFAULT: [string, string] = ['', 'Default']
const EFFORT: [string, string][] = [DEFAULT, ['low', 'Low'], ['medium', 'Medium'], ['high', 'High'],
  ['xhigh', 'Extra high'], ['max', 'Max']]
const agentInfo: SettingsInfo['agents'] = [
  { id: 'claude', name: 'Claude', remote_label: 'Remote control',
    remote_hint: 'Use this session from claude.ai/code or the Claude app', options: [
      { key: 'model', label: 'Model', choices: [DEFAULT, ['fable', 'Fable'], ['opus', 'Opus 5.6'], ['sonnet', 'Sonnet 5.6'], ['haiku', 'Haiku 5.5']] },
      { key: 'mode', label: 'Permission mode', choices: [['', 'Auto'], ['manual', 'Ask before changes'], ['acceptEdits', 'Accept edits'],
        ['plan', 'Plan only'], ['dontAsk', "Don't ask"]] },
      { key: 'effort', label: 'Effort', choices: EFFORT }] },
  { id: 'codex', name: 'ChatGPT', remote_label: 'ChatGPT remote',
    remote_hint: 'Use this session from the ChatGPT app, one session at a time', options: [
      { key: 'sandbox', label: 'Sandbox', choices: [DEFAULT, ['read-only', 'Read only'],
        ['workspace-write', 'Write in the folder']] },
      { key: 'approval', label: 'Ask before running commands', choices: [DEFAULT,
        ['on-request', 'When it thinks it should'], ['never', 'Never']] },
      { key: 'effort', label: 'Reasoning effort', choices: EFFORT.slice(0, 5) }] },
  { id: 'agy', name: 'Antigravity', remote_label: 'Remote control',
    remote_hint: 'Use this session from Antigravity on another device', options: [
      { key: 'mode', label: 'Mode', choices: [DEFAULT, ['accept-edits', 'Accept edits'], ['auto', 'Auto'],
        ['plan', 'Plan only']] },
      { key: 'effort', label: 'Effort', choices: EFFORT },
      { key: 'sandbox', label: 'Sandbox the terminal', choices: [['', 'Off'], ['on', 'On']] }] },
  { id: 'cursor', name: 'Cursor', remote_label: '', remote_hint: '', options: [
    { key: 'model', label: 'Model', choices: [DEFAULT, ['auto', 'Auto'], ['composer-2.5', 'Composer 2.5']] },
    { key: 'mode', label: 'Mode', choices: [DEFAULT, ['plan', 'Plan only'], ['ask', 'Ask (read only)']] },
    { key: 'sandbox', label: 'Sandbox', choices: [DEFAULT, ['enabled', 'On'], ['disabled', 'Off']] }] },
]

// the portal key setup walks from waiting to done a few seconds after it starts
let keySince = 0
function keyStatus(): KeySetup {
  const t = Date.now() - keySince
  if (!keySince) return { state: 'stopped', title: '', text: '', user: '' }
  if (t < 6000) return { state: 'waiting', title: 'Sign in to the portal',
    text: 'Sign in in the window that opened. The app does the rest by itself.', user: '' }
  if (t < 8000) return { state: 'working', title: 'Signed in as jdoe',
    text: "Adding this computer's key to your account…", user: 'jdoe' }
  return { state: 'done', title: 'Signed in as jdoe', text: 'Key added. Connecting…', user: 'jdoe' }
}

const none = () => typeof location !== 'undefined' && new URLSearchParams(location.search).has('noclusters')

const sessions: Session[] = [
  typeof location !== 'undefined' && new URLSearchParams(location.search).has('nonode')  // ?nonode: no compute node yet
    ? { id: 'wulver', state: 'Connected', connected: true }
    : { id: 'wulver', state: 'Connected', connected: true, node: 'n0042', job: '123456', owned: true },
  { id: 'yale', state: 'Connected', connected: true },
  typeof location !== 'undefined' && new URLSearchParams(location.search).has('maintenance')  // ?maintenance
    ? { id: 'sdsc', state: 'Error', connected: false, detail: 'SDSC Expanse is down for maintenance 8:00 to 21:00 today.',
      detail_link: 'https://hpc.example.edu/maintenance' }
    : { id: 'sdsc', state: 'Disconnected', connected: false },
  { id: 'delta', state: 'Disconnected', connected: false },
  // your account on the Lab server can use sudo: its menu has People (?nosudo: it can't)
  { id: 'srv-lab-server', state: 'Connected', connected: true, slurm: false,
    admin: typeof location === 'undefined' || !new URLSearchParams(location.search).has('nosudo') },
]

const logs: Record<string, string[]> = {
  wulver: ['09:14:02  VPN vpn.njit.edu is up', '09:14:05  Signing in as jdoe', '09:14:11  Duo approved',
    '09:14:12  Requesting 4 cores · 16 GB · 4 h', '09:14:31  Node n0042 (job 123456)'],
  yale: ['09:20:40  VPN access.yale.edu is up', '09:20:44  Signing in as jdoe', '09:20:52  Duo approved'],
  sdsc: [],
  delta: [],
  'srv-lab-server': ['09:30:01  Signing in as jdoe with the key', '09:30:02  Signed in, no Slurm here'],
}

const limits = {
  partitions: { general: 4320, debug: 480, gpu: 2880, shared: 2880, day: 1440 } as Record<string, number>,
  qos: { low: 1440, standard: 4320 } as Record<string, number>,
  nodes: { general: [128, 500], debug: [128, 500], gpu: [128, 500], shared: [128, 248], day: [64, 248] } as
    Record<string, [number, number]> }

const DEMO_GPUS: Record<string, Gpu[]> = {
  wulver: [
    { type: 'a100_10g', label: 'A100, 10 GB slice', memory_gb: 10, slice: true, partitions: ['gpu'], max_per_job: 1 },
    { type: 'a100_20g', label: 'A100, 20 GB slice', memory_gb: 20, slice: true, partitions: ['gpu'], max_per_job: 1 },
    { type: 'a100_40g', label: 'A100, 40 GB slice', memory_gb: 40, slice: true, partitions: ['gpu'], max_per_job: 1 },
    { type: 'l40', label: 'L40', memory_gb: 48, slice: false, partitions: ['gpu'], max_per_job: 2 },
    { type: 'a100', label: 'A100', memory_gb: 80, slice: false, partitions: ['gpu'], max_per_job: 4 }],
  yale: [
    { type: 'a5000', label: 'RTX A5000', memory_gb: 24, slice: false, partitions: ['gpu'], max_per_job: 4 },
    { type: 'l40s', label: 'L40S', memory_gb: 48, slice: false, partitions: ['gpu'], max_per_job: 4 },
    { type: 'h100', label: 'H100', memory_gb: 80, slice: false, partitions: ['gpu_h100'], max_per_job: 4 },
    { type: 'h200', label: 'H200', memory_gb: 141, slice: false, partitions: ['gpu_h200'], max_per_job: 8 }],
  sdsc: [{ type: '', label: 'V100', memory_gb: 32, slice: false, partitions: ['gpu-shared', 'gpu'], max_per_job: 4 }],
  delta: [
    { type: 'nvidia_a40', label: 'A40', memory_gb: 48, slice: false, partitions: ['gpuA40x4'], max_per_job: 4 },
    { type: 'nvidia_a100', label: 'A100', memory_gb: 40, slice: false, partitions: ['gpuA100x4', 'gpuA100x8'], max_per_job: 8 },
    { type: 'h200', label: 'H200', memory_gb: 141, slice: false, partitions: ['gpuH200x8'], max_per_job: 8 }],
}

/** A cluster's settings as saved here, for the other demo answers (tools.setup reads the VS Code job from it). */
export const demoCluster = (id: string) => clusters.find((c) => c.id === id)
/** Whether a cluster is connected in the demo right now (the usage answers follow it). */
export const demoConnected = (id: string) => !!sessions.find((s) => s.id === id)?.connected
export const demoNode = (id: string) => sessions.find((s) => s.id === id)?.node ?? ''

function find<T extends { id: string }>(list: T[], id: string) {
  return list.find((x) => x.id === id)!
}

function log(id: string, line: string) {
  const t = new Date().toLocaleTimeString('en-GB', { hour12: false })
  logs[id] = [...logs[id], `${t}  ${line}`].slice(-1000)
}

/** Walk a session through states, one step after another. */
const timers: Record<string, number[]> = {}  // a cluster's pending steps, dropped when new ones start (Cancel)

// a browser reads the sessions again and again: the seconds until the next push count down here, as in the backend
const resendAt: Record<string, number> = {}
const left = (s: Session) => Math.max(0, ((resendAt[s.id] ?? 0) - Date.now()) / 1000)

function steps(id: string, list: Step[]) {
  for (const t of timers[id] ?? []) clearTimeout(t)
  timers[id] = []
  let wait = 0
  for (const [ms, change, line] of list) {
    wait += ms
    timers[id].push(window.setTimeout(() => {
      const s = find(sessions, id)
      Object.assign(s, { detail: '' }, change)
      if (change.duo_resend) resendAt[id] = Date.now() + change.duo_resend.in * 1000
      if (line) log(id, line)
    }, wait))
  }
}

const DUO_MS =  // how long Duo waits; design work: ?duowait=60
  Number(typeof location === 'undefined' ? 3.5 : new URLSearchParams(location.search).get('duowait') ?? 3.5) * 1000

/** A new push, as connect/duo_resend.py: out after a moment, the next one 5 seconds later than this one could be. */
function resendDuo({ cluster }: { cluster: string }) {
  const s = find(sessions, cluster)
  const count = (s.duo_resend?.count ?? 0) + 1
  const waiting = { state: s.state, duo_for: s.duo_for, detail: s.detail }
  steps(cluster, [[0, { ...waiting, duo_resend: { count, sending: true, in: 0 } }, 'You asked for a new Duo request'],
    [1500, { ...waiting, duo_resend: { count, sending: false, in: 5 * (count + 1) } }, 'Duo push sent'],
    [DUO_MS, { state: 'Connected', connected: true }, 'Signed in']])
  return { sent: true, in: 0 }
}

/** Add a server: it shows up disconnected, Connect signs in with the key. */
export function demoAdd(c: Cluster) {
  clusters.push(c)
  sessions.push({ id: c.id, state: 'Disconnected', connected: false })
  logs[c.id] = []
}

/** Remove server: refused while connected, as the backend does. */
export function demoRemove(id: string) {
  if (sessions.find((s) => s.id === id)?.connected) throw new Error('Disconnect first.')
  clusters.splice(clusters.findIndex((c) => c.id === id), 1)
  sessions.splice(sessions.findIndex((s) => s.id === id), 1)
  delete logs[id]
}

export const demoClusters = () => clusters

function connect({ cluster, vpn_only, setup }: { cluster: string; vpn_only?: boolean; setup?: boolean }) {
  const c = find(clusters, cluster)
  if (c.kind === 'server') {  // the key only: no VPN, no Duo, no node
    steps(cluster, [[0, { state: 'Signing in', detail: 'Signing in as jdoe with the key' }, 'Signing in as jdoe with the key'],
      [900, { state: 'Connected', connected: true, slurm: !!c.slurm, admin: c.id === 'srv-lab-server' },
        c.slurm ? 'Signed in' : 'Signed in, no Slurm here']])
    return null
  }
  const node = c.request_node_on_connect && !vpn_only && !setup
  const job = String(123500 + Math.floor(Math.random() * 400))
  const plan: Step[] = []
  if (c.vpn.enabled) plan.push([0, { state: 'Connecting VPN', detail: c.vpn.gateway }, `Starting VPN ${c.vpn.gateway}`])
  if (setup) {
    plan.push([1500, { state: 'Disconnected', connected: false, detail: '' }, 'VPN is up for key setup'])
  } else if (vpn_only) {
    plan.push([1500, { state: 'Connected', connected: false, detail: 'VPN only' }, 'VPN is up'])
  } else {
    plan.push([c.vpn.enabled ? 1200 : 0, { state: 'Signing in', detail: 'Signing in as jdoe' }, 'Signing in as jdoe'])
    plan.push(c.second_factor === 'code'
      ? [1500, { state: 'Signing in', detail: 'Code accepted' }, 'Code accepted']
      : [1200, { state: 'Approve Duo on your phone', detail: 'Duo push sent to your phone', duo_for: 'ssh',
        duo_resend: { count: 0, sending: false, in: 5 } }, 'Duo push sent'])
    plan.push([DUO_MS, node ? { state: 'Requesting compute node', connected: true, detail: summaryOf(c) }
      : { state: 'Connected', connected: true }, 'Signed in'])
    if (node) plan.push([2000, { state: 'Connected', connected: true, node: 'n0107', job, owned: true },
      `Node n0107 (job ${job})`])
  }
  steps(cluster, plan)
  return null
}

export const answers: Record<string, unknown> = {
  'app.version': { version: 'demo' },
  'app.log': null,  // the window's error lines for the backend's log: nowhere to write them in the demo
  'backup_file.export': () => ({ path: '/home/jdoe/Documents/hpc-hub-backup-2026-11-18.hpchub', ...BACKUP }),
  'backup_file.inspect': () => BACKUP,
  'backup_file.restore': () => ({ files: 3, logins: 3, aside: '' }),
  'app.clear_chats': { lists: 0 },
  'app.reset': { ready: 1 },
  'app.uninstall': { ready: 1, notes: [] },
  'app.remove': null,
  'app.remove_stop': null,
  'app.reset_info': { folders: ['~/.config/hpc-hub', '~/.cache/hpc-hub', '~/.local/share/hpc-hub'],
    clusters: ['Wulver (NJIT)', 'Yale Bouchet'], kept: KEPT },
  'clusters.list': () => none() ? [] : clusters,  // ?noclusters: the app after the welcome's Skip
  'sessions.list': () => (none() ? [] : sessions).map((s) => ({ ...s, ...(s.duo_resend ? { duo_resend: { ...s.duo_resend, in: left(s) } } : {}) })),
  'clusters.log': ({ cluster }: { cluster: string }) => logs[cluster] ?? [],
  'clusters.connect': connect,
  'clusters.disconnect': ({ cluster }: { cluster: string }) => {
    steps(cluster, [[0, { state: 'Disconnecting' }, 'Disconnecting'],
      [1200, { state: 'Disconnected', connected: false, node: '', job: '' }, 'Disconnected']])
    return null
  },
  'clusters.reset': ({ cluster }: { cluster: string }) => {
    const c = find(clusters, cluster)
    if (c.kind === 'server') throw new Error('A server you added has no reset. Use Remove server instead.')
    if (find(sessions, cluster).state !== 'Disconnected') {
      steps(cluster, [[0, { state: 'Disconnecting' }, 'Disconnecting'],
        [800, { state: 'Disconnected', connected: false, node: '', job: '' }, 'Disconnected']])
    }
    Object.assign(c, structuredClone(find(SHIPPED, cluster)))
    return structuredClone(c)
  },
  'clusters.resend_duo': resendDuo,
  'clusters.cancel': ({ cluster }: { cluster: string }) => {
    if (find(sessions, cluster).state === 'Requesting compute node') {
      steps(cluster, [[300, { state: 'Connected', connected: true, detail: '' }, 'You stopped waiting for a node']])
    } else {
      steps(cluster, [[300, { state: 'Disconnected', connected: false, detail: 'You cancelled the sign-in.' },
        'You cancelled the sign-in.']])
    }
    return null
  },
  'clusters.stop_waiting': ({ cluster }: { cluster: string }) => {
    steps(cluster, [[300, { state: 'Connected', connected: true, detail: '' }, 'You stopped waiting for a node']])
    return null
  },
  'clusters.request_node': ({ cluster, profile: p, remember }:
    { cluster: string; profile?: Profile; remember?: boolean }) => {
    const c = find(clusters, cluster)
    if (p && remember) c.profile = { ...c.profile, ...p }
    steps(cluster, [[0, { state: 'Requesting compute node', connected: true, detail: 'Job 123777 waiting in queue' },
      'Requesting a node'], [2500, { state: 'Connected', connected: true, node: 'n0311', job: '123777', owned: true },
      'Node n0311 (job 123777)']])
    return null
  },
  'clusters.waiting_node': null,
  'clusters.cancel_waiting': null,
  'clusters.release_node': ({ cluster }: { cluster: string }) => {
    const s = find(sessions, cluster)
    log(cluster, s.owned ? `Released job ${s.job}` : `Stopped using your job ${s.job}, it keeps running`)
    Object.assign(s, { node: '', job: '', owned: false })
    return null
  },
  'clusters.update': ({ cluster, changes }: { cluster: string; changes: Partial<Cluster> }) => {
    const c = find(clusters, cluster)
    Object.assign(c, { ...changes, profile: { ...c.profile, ...changes.profile }, vpn: { ...c.vpn, ...changes.vpn } })
    return { ...c }
  },
  'clusters.login': ({ cluster }: { cluster: string }): Logins => ({
    ssh: { username: new URLSearchParams(location.search).has('nouser') ? '' : 'jdoe', password: cluster !== 'sdsc' },
    vpn: { username: cluster === 'yale' ? 'jane.doe@example.edu' : '', password: false },
  }),
  'clusters.set_login': () => null,
  // the password "wrong" is refused, like the cluster asking for it again
  'clusters.check_login': ({ username, password }: { username: string; password: string }) =>
    new Promise((done) => setTimeout(() => done(password === 'wrong'
      ? { ok: false,
        text: `Wulver (NJIT) didn't accept the password for ${username}. Type it again, or check your UCID.` }
      : password === 'offvpn'  // the demo's stand-in for a cluster behind a VPN that isn't on yet
        ? { ok: null, text: "HPC Hub can't check this password yet: Wulver (NJIT) can only be reached through its VPN, "
            + "which isn't on yet. It's checked when you connect, and if it's wrong you can type it again then." }
        : { ok: true, text: '' }), 1200)),
  'clusters.forget_logins': () => null,
  // where a remembered password is kept: ?store=gnome-keyring|kwallet|keychain|windows|phone for design work,
  // else the browser's own system's
  'clusters.password_store': () => {
    const asked = new URLSearchParams(location.search).get('store')
    const ua = navigator.userAgent
    return { store: asked ?? (/Android/.test(ua) ? 'phone' : /Mac/.test(ua) ? 'keychain' : /Windows/.test(ua) ? 'windows'
      : 'gnome-keyring') }
  },
  'clusters.maintenance': (): Maintenance => ({ start: '2026-11-10T07:50:00', tz: 'EST', minutes_left: 2345, active: false }),
  'clusters.partitions': ({ partition, qos }: { partition?: string; qos?: string }): Limits => {
    const caps: [number, string][] = []
    const part = partition || 'general'
    if (limits.partitions[part]) caps.push([limits.partitions[part], `partition ${part}`])
    if (qos && limits.qos[qos]) caps.push([limits.qos[qos], `QoS ${qos}`])
    const top = caps.sort((a, b) => a[0] - b[0])[0]
    const [cores, memory_gb] = limits.nodes[part] ?? [null, null]
    // like Wulver: debug takes only the debug priority, and gpu is GPU nodes only
    const refused = part === 'debug' && (qos || 'low') !== 'debug'
    return { known: true, partitions: Object.keys(limits.partitions), default_partition: 'general',
      qos: part === 'debug' ? ['debug'] : Object.keys(limits.qos), default_qos: 'low', needs_gpu: part === 'gpu', gpu_queues: ['gpu'],
      qos_refused: refused ? `The debug queue takes priority debug, not ${qos || 'low'}.` : '',
      qos_fix: refused ? 'debug' : '', qos_note: part === 'debug' ? 'The debug queue takes priority debug only.' : '',
      accounts: ['mygroup', 'abc123', 'dept_x', '2025-fall-cs-100-jdoe'], hidden_accounts: [],
      account_notes: { '2025-fall-cs-100-jdoe': 'Ended (fall 2025)' },
      default_account: 'mygroup', longest: top?.[0] ?? null, why: top?.[1] ?? '', cores, memory_gb,
      // like Wulver: the GPU queue gives each core 3.9 GB, and Standard leaves out the L40
      mem_per_core_gb: part === 'gpu' ? 3.92 : null, gpu_caps: (qos || 'low') === 'standard' ? { l40: 0 } : {},
      billing: { weights: { cpu: 1, mem: 0.25, gpu: 0, 'gpu:a100': 16, 'gpu:a100_40g': 8, 'gpu:a100_20g': 4,
        'gpu:a100_10g': 2, 'gpu:l40': 8 }, max: 'gres', factor: ['low', 'debug'].includes(qos || 'low') ? 0 : 1 } }
  },
  // Slurm's gres column on each cluster
  'clusters.gpus': ({ cluster }: { cluster: string }) => ({ known: cluster !== 'sdsc', gpus: DEMO_GPUS[cluster] ?? [] }),
  'clusters.hide_group': ({ account, hide }: { account: string; hide?: boolean }) => (hide === false ? [] : [account]),
  'question.answer': () => null,
  'cluster_settings.get': ({ cluster }: { cluster: string }): SettingsInfo => ({
    cluster: structuredClone(find(clusters, cluster)), agents: agentInfo,
    chrome_window: { value: 'hpc-hub:chrome-window', offered: true },
    protocols: ['anyconnect', 'gp', 'nc', 'pulse', 'f5', 'fortinet', 'array'] }),
  'cluster_settings.save': ({ cluster, changes }: { cluster: string; changes: Partial<Cluster> }) => {
    const c = find(clusters, cluster)
    if (changes.vpn?.enabled && !changes.vpn.gateway) throw new Error('VPN gateway is empty')
    Object.assign(c, { ...changes, profile: { ...c.profile, ...changes.profile }, vpn: { ...c.vpn, ...changes.vpn } })
    return structuredClone(c)
  },
  'keysetup.start': () => { keySince = Date.now(); return keyStatus() },
  'keysetup.status': keyStatus,
  'keysetup.stop': () => { keySince = 0; return null },
}
