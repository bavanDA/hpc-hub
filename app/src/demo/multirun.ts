// Demo data for Run on several clusters: made-up runs as multirun.runs and multirun.status send them, so the Jobs page
// shows its run tabs and boards. heatwave r3fa91c is going: Wulver is at its SU cap (Change cap raises it), Yale has none,
// and SDSC is in the run with Jobs here off (no jobs go there). genes has two runs waiting with the same jobs (the
// yellow line; Stop the older one stops it here), and survey has two finished runs (the Done menu).
import type { Board, Pick, Picker, PickRow, RunList, RunStatus, RunSummary, SuLeft } from '../types/multirun'
import { demoConnected } from './clusters'
import type { Started } from '../types/tools'

const now = Math.floor(Date.now() / 1000)
const FOLDER = '/mmfs1/project/mygroup/jdoe/heatwave'
const WULVER = { id: 'wulver', name: 'Wulver (NJIT)', rank: 1, agent: 'claude' }
const YALE = { id: 'yale', name: 'Yale Bouchet', rank: 2, agent: '' }

/** Another run of the demo: on Wulver and Yale, its project in the group's folder. */
const other = (id: string, project: string, hours: number, jobs: number): RunSummary => ({ id, project, cluster: 'wulver',
  cluster_name: 'Wulver (NJIT)', folder: `/mmfs1/project/mygroup/jdoe/${project}`, created: now - hours * 3600, jobs,
  clusters: [WULVER, YALE] })

const runs: RunList = {
  runs: [{ id: 'r3fa91c', project: 'heatwave', cluster: 'wulver', cluster_name: 'Wulver (NJIT)', folder: FOLDER,
    created: now - 5 * 3600, jobs: 7, clusters: [WULVER, YALE, { id: 'sdsc', name: 'SDSC Expanse', rank: 3, agent: '' }] },
  other('r7b21c0', 'genes', 20, 5), other('r6e40d2', 'genes', 26, 5),
  other('r1c09aa', 'survey', 50, 4), other('r0b55f1', 'survey', 120, 6)],
  errors: [],
}

// the other runs' jobs: [Wulver's copy, Yale's copy] for each
const OTHER: Record<string, [string, string][]> = {
  r7b21c0: Array(5).fill(['waiting', 'waiting']),
  r6e40d2: Array(5).fill(['waiting', 'waiting']),
  r1c09aa: [['done', 'cancelled'], ['failed', 'failed'], ['cancelled', 'done'], ['done', 'cancelled']],
  r0b55f1: Array(6).fill(['done', 'cancelled']),
}
const stopped = new Set<string>()  // Stop all and Stop the older one cancel what waits

function otherBoard(run: string): Board {
  const name = run === 'r1c09aa' || run === 'r0b55f1' ? 's' : 'g'
  const gone = (c: string) => stopped.has(run) && c === 'waiting' ? 'cancelled' : c
  return {
    jobs: OTHER[run].map(([w, y], i) => ({ name: `${name}0${i + 1}`, cells: { wulver: gone(w), yale: gone(y) } })),
    watchers: { wulver: { agent: 'claude', last_look: stopped.has(run) || name === 's' ? null : now - 200, kind: 'scrontab' } },
    notes: [], events: [],
  }
}

// [job, Wulver's copy, Yale's copy ('' when the job is too big for Yale's nodes), the cluster that has it]
const cells: [string, string, string, string][] = [
  ['g01', 'done', 'cancelled', 'wulver'], ['g02', 'lost', 'running', 'yale'], ['g03', 'running', 'lost', 'wulver'],
  ['g04', 'running', 'lost', 'wulver'], ['g05', 'fixed', 'failed', ''], ['g06', 'waiting', 'waiting', ''],
  ['g07', 'waiting', '', ''],
]

// the SU each cluster spent in this run, and its cap (multirun.cap changes it)
const spent: Record<string, number> = { wulver: 1_512, yale: 640, sdsc: 0 }
const caps: Record<string, number | null> = { wulver: 1_500, yale: null, sdsc: null }
const capped = (id: string) => caps[id] !== null && spent[id] >= (caps[id] ?? 0)

function status({ run }: { run: string }): RunStatus {
  if (run in OTHER) return { board: otherBoard(run), checked: Math.floor(Date.now() / 1000), missing: [], unread: [] }
  return {
    board: {
      jobs: cells.map(([name, w, y, by]) => {
        const gone = (c: string) => stopped.has(run) && c === 'waiting' ? 'cancelled' : c
        const yale = y && gone(y)
        const wulver = w === 'waiting' && name === 'g07' && capped('wulver') ? 'capped' : gone(w)  // not sent: Wulver is at its cap
        return { name, cells: { ...(yale ? { wulver, yale } : { wulver }), sdsc: 'nojobs' } as Record<string, string>, claimed_by: by }
      }),
      watchers: { wulver: { agent: 'claude', last_look: now - 140, kind: 'scrontab' },
        yale: { agent: '', last_look: null, kind: '' } },
      notes: [{ time: '2026-12-08 10:42', who: 'Claude on Wulver',
        text: 'g05 ran out of memory at 64G. Raised --mem to 96G in run.slurm and sent it again.' }],
      events: [
        `${now - 5 * 3600} wulver submitted g01 7 jobs`, `${now - 5 * 3600 + 20} yale submitted g01 7 jobs`,
        `${now - 4 * 3600} wulver claimed g01 started first`,
        `${now - 4 * 3600 + 30} yale cancelled g01 claimed by wulver`,
        `${now - 3 * 3600} yale claimed g02 started first`,
        `${now - 3 * 3600 + 40} wulver claimed g04 first`, `${now - 3 * 3600 + 90} yale lost g04 job 4473`,
        `${now - 2 * 3600} yale failed g05 job 4475 exit 137`, `${now - 2 * 3600 + 300} wulver fixed g05 --mem 96G`,
        `${now - 2 * 3600 + 310} wulver resubmitted g05`, `${now - 3600} wulver finished g01`,
      ],
    },
    checked: Math.floor(Date.now() / 1000),
    missing: [],
    unread: [],
    su: Object.fromEntries(Object.keys(spent).map((id) => [id, { spent: spent[id], cap: caps[id] }])),
  }
}

const started = (): Started => ({ argv: ['ssh', '-tt', 'jdoe@wulver'], name: `hpchub-claude-123456-${now}`,
  node: 'n0042', title: 'Claude · Several clusters', color: '#d97757' })

// The chat's Turbo window: Wulver (the chat's own, with low, normal and high to pick from), Yale (one QoS, no SU limit) and SDSC
// (not connected: its row fills in once it is). Accounts and SUs are made up.
let picks: Pick[] = []
const home = (folder: string) => folder.replace(/^\/home\/jdoe/, '~')
const NAMES: Record<string, string> = { wulver: 'Wulver (NJIT)', yale: 'Yale Bouchet', sdsc: 'SDSC Expanse' }

function pickRows({ cluster, folder }: { cluster: string; folder: string }): Picker {
  const base = (id: string): PickRow => ({ id, name: NAMES[id], connected: demoConnected(id), here: id === cluster,
    use: id === cluster || demoConnected(id), rank: 0, folder: id === cluster ? folder : home(folder), agent: id === cluster ? 'claude' : '',
    known: false, account: '', accounts: [], partition: '', queues: [], qos: '', free_qos: [], su_cap: null, jobs: true })
  // an account with the same priorities on each of these queues
  const account = (name: string, queues: string[], qos: string[], usual: string, ended = '') => ({ name, ended,
    qos: Object.fromEntries(queues.map((q) => [q, qos])), default_qos: Object.fromEntries(queues.map((q) => [q, usual])) })
  const queue = (name: string, cores: number, gb: number) => ({ name, sizes: { '': [cores, gb] as [number, number] } })
  const full: Record<string, PickRow> = {
    wulver: { ...base('wulver'), known: true, account: 'abc123', qos: 'normal', free_qos: ['low'], su_cap: 1_500,
      partition: 'general', queues: [queue('general', 128, 500), queue('bigmem', 128, 2000)],
      accounts: [account('abc123', ['general', 'bigmem'], ['low', 'normal', 'high'], 'normal'),
        account('ab12', ['general', 'bigmem'], ['low', 'normal'], 'normal'),
        account('2025-fall-cs-100-jdoe', ['general'], ['course'], '', 'fall 2025')] },
    yale: { ...base('yale'), known: true, account: 'pi_jdoe', qos: 'normal', partition: 'day',
      queues: [queue('day', 64, 990), queue('week', 64, 990)],
      accounts: [account('pi_jdoe', ['day', 'week'], ['normal'], 'normal')] },
    sdsc: demoConnected('sdsc') ? { ...base('sdsc'), known: true, account: 'abc123', qos: 'shared-normal',
      partition: 'shared', queues: [queue('shared', 128, 248)],
      accounts: [account('abc123', ['shared'], ['shared-normal'], 'shared-normal')] }
      : base('sdsc'),
  }
  const saved = new Map(picks.map((p) => [p.id, p]))
  const rows = Object.keys(NAMES).map((id) => {
    const p = saved.get(id)
    return p ? { ...full[id], use: true, folder: id === cluster ? folder : p.folder, account: p.account || full[id].account,
      partition: p.partition || full[id].partition, qos: p.qos || full[id].qos, agent: p.agent as PickRow['agent'],
      su_cap: full[id].connected ? p.su_cap : null, jobs: p.jobs !== false } : { ...full[id], use: saved.size ? id === cluster : full[id].use }
  })
  rows.sort((a, b) => (saved.get(a.id)?.rank ?? 99) - (saved.get(b.id)?.rank ?? 99))
  return { project: folder.split('/').pop() ?? folder, rows: rows.map((r, i) => ({ ...r, rank: i + 1 })) }
}

const left = (n: number, cap: number): SuLeft => ({ left: n, cap, used: cap - n, period: '' })
const SU: Record<string, Record<string, SuLeft>> = {
  wulver: { abc123: left(182_400, 300_000), ab12: left(9_150, 50_000) },
  yale: { pi_jdoe: { left: 0, cap: 0, used: 8_120, period: 'FY27' } },
  sdsc: { abc123: left(41_000, 100_000) },
}

function savePicks({ picked }: { picked: Pick[] }) {
  picks = picked
  const word = (v: string) => v || 'default'
  const items = picked.map((p) => `${p.rank}. ${NAMES[p.id]} [${p.id}] (account ${word(p.account)}; queue ${word(p.partition)}; priority ${word(p.qos)}; `
    + `folder ${word(p.folder)}${p.su_cap === null ? '' : `; SU cap ${p.su_cap}`}${p.jobs === false ? '; no jobs here' : ''}${p.agent ? `; agent ${p.agent === 'codex' ? 'Codex' : 'Claude'}` : ''}).`)
  return { picked, message: `Use these clusters, in this order: ${items.join(' ')} HPC Hub keeps them: hpchub clusters lists them under "picked".` }
}

export const answers: Record<string, unknown> = {
  'multirun.picker': pickRows,
  'multirun.su': ({ cluster }: { cluster: string }) => ({ accounts: SU[cluster] ?? {} }),
  'multirun.save_picks': savePicks,
  'multirun.runs': runs,
  'multirun.status': status,
  'multirun.stop': ({ run }: { run: string }) => { stopped.add(run); return { stopped: true, result: null } },
  'multirun.cap': ({ cid, cap }: { cid: string; cap: number | null }) => { caps[cid] = cap; return { cap } },
  'multirun.start': started,
  'multirun.chats': null,
}
