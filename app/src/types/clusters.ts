import { t, tn, type TextKey } from '../i18n'

export type Profile = {
  cpus: number
  mem_gb: number
  time: string
  partition: string
  account?: string
  qos?: string
  gpus?: number
  gpu_type?: string  // Slurm's gres type (a100_10g, h100); '' = any GPU
  extra_args?: string
}

type Vpn = {
  enabled: boolean
  gateway: string
  same_login_as_ssh?: boolean
  protocol?: string
  useragent?: string
  authgroup?: string
  split_tunnel?: boolean
  domains?: string
  routes?: string
  browser?: string
}

export type VsCode = {
  command: string
  setup: string
  workdir: string
  open_links: boolean
  open_in: 'desktop' | 'browser'
  ask?: boolean  // show the VS Code window before it starts
  compute: Profile
}

export type AgentId = 'claude' | 'codex' | 'agy' | 'cursor'

/** "" = the agent's default. */
export type AgentSettings = {
  command: string
  workdir: string
  new_node: boolean
  remote: boolean
  model: string
  mode: string
  effort: string
  sandbox: string
  approval: string
}

export type Cluster = {
  id: string
  name: string
  host: string
  port?: number
  duo_answer?: string
  second_factor?: 'duo' | 'code'
  portal?: string
  org?: string  // who runs it: "NJIT"
  short?: string  // "Yale" for "Yale Bouchet"
  key_page?: string  // a page where you paste your public SSH key (Yale)
  key_page_note?: string
  key_help?: string  // a guide to SSH keys for it ("" = GitHub's)
  username_label?: string  // what it calls your username: UCID, NetID
  password_only?: boolean  // its SSH server takes no keys
  key_login?: boolean  // takes SSH keys: the phone app gets a key of its own (hpc_hub/api/methods/pairing.py)
  password_too?: boolean  // with key_page: a password works as well
  code_setup?: string
  help_email?: string  // the help desk the cluster publishes (its file in hpc_hub/clusters)
  code_sign_in?: string  // how to sign in on its authenticator setup page
  request_node_on_connect?: boolean
  ask_node?: boolean  // with request_node_on_connect: show the node's settings first
  reuse_running_job?: boolean
  vpn: Vpn
  profile: Profile
  vscode?: VsCode
  kind?: 'cluster' | 'server'  // server: one you added yourself (Add a server); missing on an older backend
  slurm?: boolean  // a server: whether Check (and the last sign-in) found Slurm on it
  machine?: Machine | null  // a server: what Check read on it
} & Partial<Record<AgentId, AgentSettings>>

/** What Check read on a server (hpc_hub/core/machine.py). gpus: one name for each GPU ("A100", "A100"). */
export type Machine = { os: string; cores: number; mem_gb: number; gpus: string[]; hostname: string }

/** What the settings dialog needs besides the cluster (cluster_settings.get). */
export type SettingsInfo = {
  cluster: Cluster
  chrome_window: { value: string; offered: boolean }  // our own Chrome window's vpn.browser value
  protocols: string[]
  agents: { id: AgentId; name: string; remote_label: string; remote_hint: string
    options: { key: keyof AgentSettings; label: string; choices: [string, string][] }[] }[]
}

/** The portal key setup (keysetup.status). */
export type KeySetup = {
  state: 'waiting' | 'working' | 'done' | 'failed' | 'stopped'
  title: string
  text: string
  user: string
}

export type State = 'Disconnected' | 'Connecting VPN' | 'Signing in' | 'Approve Duo on your phone' |
  'Requesting compute node' | 'Connected' | 'Disconnecting' | 'Error'

export type DuoResend = { count: number; sending: boolean; in: number }

export type Session = {
  id: string
  state: State
  connected?: boolean
  detail?: string
  node?: string
  job?: string
  owned?: boolean
  waiting_job?: string  // job id waiting in Slurm while state === WAITING
  waiting_start?: string  // Slurm's estimated start time (ISO-8601 with cluster offset), or ""
  waiting_reason?: string  // plain-English reason the node request waits, or ""
  pick_node?: boolean  // connected, waiting for you to pick a node (ask_node)
  reconnecting?: boolean  // dropped; connects again by itself once the network is back (api/reconnect.py)
  wrong_password?: boolean  // the last sign-in failed because the cluster refused the password
  duo_for?: 'vpn' | 'ssh' | ''  // while Duo waits: which sign-in it is for (connect/session.py duo_for)
  // the Duo push can be sent again: how many times it was, the seconds until it may be, and whether one is on its way
  // (connect/duo_resend.py). null: this one can't be sent again from here. Missing: an older backend
  duo_resend?: DuoResend | null
  lost_why?: string  // the connection was lost: why, in a sentence, when the backend knows ("" or missing: it doesn't)
  detail_link?: string  // a page about the error (the cluster's maintenance page): Details
  needs_password?: boolean  // reconnecting by itself stopped: no password kept (Remember password off), Reconnect asks
  slurm?: boolean  // signed in: whether it runs Slurm now (a server may not)
  admin?: boolean  // a server: your account there is in a sudo group (read at sign-in); People is in its menu
}

/** Saved usernames; password only says whether one is saved, it never comes back. */
export type Logins = Record<'ssh' | 'vpn', { username: string; password: boolean }>

/** Slurm's billing weights: SUs an hour per core, per GB and per GPU ("gpu:a100"; "gpu" for any), how they add up
 *  ('gres': the bigger of cores and memory, plus the GPUs; 'all': the biggest; '': all added), and the priority's
 *  factor (0: free). per_su: Slurm's number for 1 SU (Expanse counts 3600 for each), and weights.node what a whole
 *  node costs where one is billed. */
export type Billing = { weights: Record<string, number>; max: '' | 'all' | 'gres'; factor: number
  free?: 'partition'  // the cluster bills no job on this partition (Yale's public ones)
  per_su?: number }

/** The cluster-wide maintenance Slurm has booked next; start and tz are the cluster's own clock. */
export type Maintenance = { start: string; tz: string; minutes_left: number; active: boolean }

/** longest: minutes, null = no limit. */
export type Limits = {
  known: boolean
  partitions: string[]
  default_partition: string
  qos: string[]
  default_qos: string
  accounts?: string[]  // the groups you may bill (Slurm accounts), less the ones you hid
  hidden_accounts?: string[]  // the ones you hid (Hide this group)
  account_notes?: Record<string, string>  // a course group whose term is over: "Ended (spring 2026)"
  default_account?: string
  longest: number | null
  why: string
  cores?: number | null      // the biggest node on this queue: the most one job can ask for
  memory_gb?: number | null
  mem_per_core_gb?: number | null  // each core comes with this much memory: asking more takes more cores
  gpu_caps?: Record<string, number>  // the priority's GPU caps: {"l40": 0} not allowed, {"": 1} at most one
  billing?: Billing | null  // what an hour costs in SUs; null where Slurm sets no weights
  qos_refused?: string  // the priority asked for waits forever on this partition: why ("" when it can run)
  qos_fix?: string  // and the one to use there instead ("" when none of yours is allowed)
  qos_note?: string  // the partition takes only some of your priorities: which
  needs_gpu?: boolean  // a queue of GPU nodes only: a job there must ask for a GPU
  gpu_queues?: string[]  // the GPU-only queues you may use: listed only with the GPU size
  asked?: string  // which partition, priority and group these are for (useLimits sets it)
}

/** chrome-window: answered "in-app" or null. web-login: the app's sign-in window, answered with JSON {token, error}. */
export type Question = {
  id: string
  kind: 'ask' | 'code' | 'chrome-window' | 'web-login' | 'confirm'
  cluster: string
  name: string
  yes?: string  // confirm: the main button's words (else Set up)
  title?: string  // confirm: answered "yes", or null for no; a sign-in that isn't the VPN's (a portal)
  host_key?: HostKey  // confirm: a server's key to trust (prompt says the same in words)
  prompt?: string
  default?: string
  note?: string  // web-login: what to say under the waiting dialog; code: what to type (else the authenticator's code)
  remember?: boolean  // ask, for a password: Remember my password, and how it starts (answered as JSON: askAnswer)
  auto?: boolean  // code: 6 digits send it by themselves (false for Duo: its texted codes are 7 digits)
  login_url?: string
  final_url?: string
  token_cookie?: string
  error_cookie?: string
  fill?: { socket: string; token: string } | null
}

export const BUSY: State[] = ['Connecting VPN', 'Signing in', 'Approve Duo on your phone', 'Requesting compute node',
  'Disconnecting']
export const DUO: State = 'Approve Duo on your phone'
export const WAITING: State = 'Requesting compute node'

// A session's state is the backend's identifier (hpc_hub/connect/state.py), compared as it is; these are its words.
const STATE_WORDS: Record<State, TextKey> = {
  'Disconnected': 'clusters.state.disconnected', 'Connecting VPN': 'clusters.state.connectingVpn',
  'Signing in': 'clusters.state.signingIn', 'Approve Duo on your phone': 'clusters.state.duo',
  'Requesting compute node': 'clusters.state.requestingNode', 'Connected': 'clusters.state.connected',
  'Disconnecting': 'clusters.state.disconnecting', 'Error': 'clusters.state.error',
}

/** A session's state as shown, in the app's language (a state this app doesn't know: as the backend says it). */
export const stateLabel = (state: string) => Object.hasOwn(STATE_WORDS, state) ? t(STATE_WORDS[state as State]) : state

/** What the second step asks for: a code says so; Duo needs no words, its push explains itself. */
export function secondStep(c: Pick<Cluster, 'second_factor'>) {
  return c.second_factor === 'code' ? t('clusters.login.secondCode') : ''
}

/** This computer's SSH key (keys.mine). */
export type MyKey = { path: string; file: string; kind: string; public: string; made: number; made_on: string }
/** A login test with only the key (keys.test). kind "wait": the cluster doesn't know the key yet. */
export type KeyTest = {
  ok: boolean; text: string; kind: 'ok' | 'wait' | 'error'
  reason?: 'ok' | 'not_yet' | 'no_vpn' | 'unreachable' | 'host_key' | 'new_key' | 'unfinished' | 'no_ssh'; last?: string
}

/** A server's own key (servers.host_key). Only a new one can be trusted. text: why it is refused, or not reached. */
export type HostKey = { state: 'known' | 'new' | 'changed' | 'revoked' | 'unreachable'; host: string; port: number
  kind: string; fingerprint: string; trusted: { kind: string; fingerprint: string }[]; text: string
  entry: string }  // changed: the name on the known key's line, for ssh-keygen -R

/** The keys an added server can use (servers.keys): only the *.pub files in ~/.ssh are listed. */
export type ServerKeys = { default: MyKey | null; keys: { file: string; path: string; kind: string }[]
  new_name: string; new_exists: boolean }
/** An account on a server (people.list). key null: not known (HPC Hub didn't make the account); last as the server
 *  said it, '' when it didn't. */
export type Person = { user: string; name: string; uid: number; sudo: boolean; locked: boolean; key: boolean | null
  last: string; you: boolean
  last_at?: number | null  // last in seconds since 1970, 0 for never; null when the server didn't say it that way
  locked_at?: number | null  // when HPC Hub locked them
  home?: string }  // their home folder, shown when Remove deletes it (an older backend leaves it out)
/** people.list: you, your user name there; admin, whether your account can use sudo; group, the sudo group. */
export type People = { you: string; admin: boolean; group: string; people: Person[] }
/** What a change on a server answered: done over HPC Hub's ssh (note: done, but its text says something to act on), or a Terminal tab to run where you type your sudo
 *  password. */
export type PeopleResult = { done: true; text: string; note?: boolean }
  | { done: false; text: string; keep_home: true }  // not removed: deleting their home folder is not safe
  | { needs_password: true; argv: string[]; title: string }

/** Check on a server (servers.check): a key test, and once signed in what it read there. */
export type ServerCheck = Omit<KeyTest, 'reason'> & { reason?: KeyTest['reason'] | string
  machine?: Machine; slurm?: boolean }

/** "4 h", "30 min", "1 d 12 h" for Slurm's "04:00:00", "00:30:00", "1-12:00:00" (the backend's words for it too,
 * hpc_hub/core/cluster_settings.py). */
export function shortTime(slurm: string) {
  const [d, hms] = slurm.includes('-') ? slurm.split('-') : ['0', slurm]
  const [h = 0, m = 0] = hms.split(':').map((x) => Number(x) || 0)
  const parts = ([['days', Number(d)], ['hours', h], ['minutes', m]] as const).filter(([, n]) => n)
    .map(([unit, n]) => t(`backend.compute.shortTime.${unit}`, { n }))
  return parts.length === 3 ? t('backend.compute.duration.three', { a: parts[0], b: parts[1], c: parts[2] })
    : parts.length === 2 ? t('backend.compute.duration.two', { a: parts[0], b: parts[1] }) : parts[0] ?? slurm
}

/** "A100 10 GB slice", "2 × H100", "GPU", or '' without one (the full names come from components/clusters/gpus.ts). */
export function gpuText(p: Profile) {
  if (!p.gpus) return ''
  const slice = /^(.*)_(\d+)g$/.exec(p.gpu_type || '')
  const base = (slice ? slice[1] : p.gpu_type || 'GPU').replace(/_/g, ' ').toUpperCase()
  const name = slice ? t('backend.compute.gpuSlice', { name: base, gb: slice[2] }) : base
  return p.gpus > 1 ? t('backend.compute.gpuCount', { n: p.gpus, name }) : name
}

/** "1 core", "4 cores". */
export const cores = (n: number | string) => tn('backend.compute.cores', Number(n), { n: String(n) })

/** "16 GB" */
export const memoryGb = (gb: number | string) => t('backend.compute.memoryGb', { gb })

/** "4 cores · 16 GB · 4 h · A100" */
export function summary(p: Profile) {
  const parts = { cores: cores(p.cpus), memory: memoryGb(p.mem_gb), time: shortTime(p.time) }
  const gpu = gpuText(p)
  return gpu ? t('backend.compute.sizeGpu', { ...parts, gpu }) : t('backend.compute.size', parts)
}
