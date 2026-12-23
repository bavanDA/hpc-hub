// Demo data for the Chat view of a Claude tab: a made-up conversation, and a question waiting for an answer.
import type { ChatEvent, ReadAnswer, Screen } from '../components/chat/model'

const CWD = '/home/jdoe/thesis'
const FILE = '~/.claude/projects/-home-jdoe-thesis/3f2a9c1e-0000-4000-8000-000000000001.jsonl'

const EVENTS: ChatEvent[] = [
  { kind: 'user', id: 'u1', text: 'The k=80 run ran out of memory again. Can you find why and resubmit it with the right size?' },
  { kind: 'text', id: 'a1', text: "I'll look at the last run's log and at what Slurm measured for the earlier runs." },
  { kind: 'tool', id: 't1', name: 'Read', input: { file_path: `${CWD}/logs/run-1606.out` } },
  { kind: 'result', id: 'r1', tool: 't1', error: false,
    text: 'k=80  building hub table (h=21)…\nslurmstepd: error: Detected 1 oom_kill event in StepId=1606.batch.\nSome of the step tasks have been OOM Killed.' },
  { kind: 'tool', id: 't2', name: 'Bash', input: { command: 'hpchub-size job.sh', description: 'What earlier runs used' } },
  { kind: 'result', id: 'r2', tool: 't2', error: false,
    text: 'run 1606  k=80  peak 41.2 GB of 32 GB asked   out of memory\nrun 1591  k=60  peak 18.7 GB of 32 GB asked   7.6 of 8 cores busy\nSuggested: --mem=50G --cpus-per-task=8 --time=02:00:00' },
  { kind: 'text', id: 'a2', text: 'The hub table grows past **32 GB** at k=80, so the job is killed partway. Its size grows with $k^{h/10}$:\n\n$$\nM_k \\approx M_{60} \\left(\\frac{k}{60}\\right)^{2.1}\n$$\n\n| run | k | peak memory | asked |\n|---|---:|---:|---:|\n| 1591 | 60 | 18.7 GB | 32 GB |\n| 1606 | 80 | 41.2 GB | 32 GB |\n\nThe runs so far are in ~/proj/notes/report.html. I\'ll ask for 50 GB, keep 8 cores, and resubmit:\n```bash\nsbatch job.sh  # about 2 hours\n```' },
  { kind: 'tool', id: 't3', name: 'Edit', input: { file_path: `${CWD}/job.sh`,
    old_string: '#SBATCH --cpus-per-task=8\n#SBATCH --mem=32G\n#SBATCH --time=02:00:00',
    new_string: '#SBATCH --cpus-per-task=8\n#SBATCH --mem=50G\n#SBATCH --time=02:00:00' } },
  { kind: 'result', id: 'r3', tool: 't3', error: false, text: 'The file job.sh has been updated.' },
  { kind: 'tool', id: 't4', name: 'TodoWrite', input: { todos: [
    { content: 'Find why k=80 failed', status: 'completed' }, { content: 'Size the job from earlier runs', status: 'completed' },
    { content: 'Resubmit and watch the first minutes', status: 'in_progress' }] } },
  { kind: 'tool', id: 't5', name: 'Bash', input: { command: 'sbatch job.sh', description: 'Submit the resized job' } },
]

let answered = ''
let mode: Screen['mode'] = 'ask'
// what you send in the demo: in the chat a moment later, as from Claude's file, and a short answer after it
const said: ChatEvent[] = []
let busyUntil = 0

function say(text: string) {
  if (text.trim().startsWith('/')) return
  const n = said.length
  setTimeout(() => said.push({ kind: 'user', id: `d${n}`, text: text.trim() }), 1200)
  busyUntil = Date.now() + 3500
  setTimeout(() => said.push({ kind: 'text', id: `d${n}-a`,
    text: 'This is the demo, so nothing ran. On a cluster Claude would answer here.' }), 3500)
}

const ASK = { id: 'demo', question: 'Do you want to proceed?', detail: 'Bash command\n\n  sbatch job.sh\n  Submit the resized job',
  permission: true, options: [{ key: '1', label: 'Yes' },
    { key: '2', label: `Yes, and don't ask again for sbatch commands in ${CWD}` },
    { key: '3', label: 'No, and tell Claude what to do differently (esc)' }] }

function read({ offset }: { offset: number }): ReadAnswer {
  const after: ChatEvent[] = answered === '3' ? [{ kind: 'result', id: 'r5', tool: 't5', error: true, text: 'You said no.' }]
    : answered ? [{ kind: 'result', id: 'r5', tool: 't5', error: false, text: 'Submitted batch job 1606417' },
      { kind: 'text', id: 'a3', text: 'Submitted. Where things stand:\n\n| | k | memory | state |\n|---|---|---|---|\n| **1591** | 60 | 18.7 of 32 GB | done |\n| **1606** | 80 | over 32 GB | out of memory |\n| **1606417** | 80 | asks `--mem=50G` | waiting |\n\nI\'ll check on it once it starts.' }] : []
  if (offset >= 0 && !after.length && !said.length) return { file: FILE, offset, size: offset, trimmed: false, cwd: CWD, events: [] }
  return { file: FILE, offset: 9000 + after.length + said.length, size: 9000, trimmed: false, cwd: CWD,
    events: [...EVENTS, ...after, ...said] }
}

// a ChatGPT tab's chat in the demo: Codex's steps, as chat_codex.py reads them from its rollout
const CODEX_CWD = '/home/jdoe/project/climate-model'
const CODEX: ChatEvent[] = [
  { kind: 'user', id: 'um-1', text: 'Why does the 2027 forecast step take twice as long as last week?' },
  { kind: 'text', id: 'msg-1', text: "I'll compare the two runs' timings." },
  { kind: 'tool', id: 'exec-1', name: 'Bash', input: { command: 'grep -h "step time" logs/forecast-*.out | tail -n 4' } },
  { kind: 'result', id: 'exec-1-r', tool: 'exec-1', error: false,
    text: 'last week  step time 41 s  (8 ranks)\nthis week  step time 87 s  (4 ranks)' },
  { kind: 'tool', id: 'exec-2-0', name: 'Patch', input: { file_path: `${CODEX_CWD}/forecast.sbatch`, change: 'update',
    diff: '@@ -2,3 +2,3 @@\n #SBATCH --time=04:00:00\n-#SBATCH --ntasks=4\n+#SBATCH --ntasks=8\n #SBATCH --mem-per-cpu=4G' } },
  { kind: 'result', id: 'exec-2-0-r', tool: 'exec-2-0', error: false, text: '' },
  { kind: 'text', id: 'msg-2', text: 'This week ran on **4 ranks** instead of 8, so each step took twice as long. I set `--ntasks=8` in `forecast.sbatch` again.' },
]
const codexRead = ({ offset }: { offset: number }): ReadAnswer => offset >= 0
  ? { file: '~/.codex/sessions/rollout-demo.jsonl', offset, size: offset, trimmed: false, cwd: CODEX_CWD, events: [] }
  : { file: '~/.codex/sessions/rollout-demo.jsonl', offset: 4000, size: 4000, trimmed: false, cwd: CODEX_CWD, events: CODEX }
const codex = (session: string) => session.startsWith('hpchub-codex-')

export const answers: Record<string, unknown> = {
  'chat.read': (a: { session: string; offset: number }) => codex(a.session) ? codexRead(a) : read(a),
  'chat.elsewhere': () => ({ ago: null }),
  'chat.read_before': () => ({ start: 0, trimmed: false, events: [], links: [] }),  // the demo chat is whole
  'chat.codex_models': () => [
    { slug: 'gpt-x', name: 'GPT-X', note: 'Most capable, for complex coding and research.', default: 'medium',
      efforts: [{ value: 'low', note: 'Fast, lighter reasoning' }, { value: 'medium', note: 'Balanced' },
        { value: 'high', note: 'Deeper reasoning' }, { value: 'xhigh', note: 'Extra deep, for hard problems' }] },
    { slug: 'gpt-x-mini', name: 'GPT-X Mini', note: 'Fast and affordable, for easier tasks.', default: 'medium',
      efforts: [{ value: 'low', note: 'Fast, lighter reasoning' }, { value: 'medium', note: 'Balanced' },
        { value: 'high', note: 'Deeper reasoning' }] },
  ],
  'chat.agy_models': () => [
    { slug: 'gemini-4-neon', name: 'Gemini 4 Neon', default: 'high',
      efforts: ['low', 'medium', 'high', 'xhigh'].map((value) => ({ value, slug: `gemini-4-neon-${value}` })) },
    { slug: 'claude-opus-5-5', name: 'Claude Opus 5.5', default: 'high',
      efforts: ['low', 'medium', 'high'].map((value) => ({ value, slug: `claude-opus-5-5-${value}` })) },
  ],
  'chat.cursor_models': () => [
    { slug: 'auto', name: 'Auto', default: '', efforts: [] },
    { slug: 'composer-2.5', name: 'Composer 2.5', default: '', efforts: [] },
    { slug: 'claude-opus-5-thinking', name: 'Claude Opus 5', default: 'high',
      efforts: ['low', 'medium', 'high'].map((value) => ({ value, slug: `claude-opus-5-thinking-${value}` })) },
  ],
  'chat.agent_usage': () => {
    const now = Math.floor(Date.now() / 1000)
    return {
      agents: [
        { id: 'claude', name: 'Claude', plan: '', as_of: now - 5 * 3600,
          windows: [
            { label: 'Weekly', left: 63, resets_at: now + 3 * 86400, reset_since: false },
            { label: 'Weekly · Fable', left: 83, resets_at: now + 3 * 86400, reset_since: false },
          ], untouched: [] },
        { id: 'codex', name: 'ChatGPT', plan: 'Plus plan', as_of: now - 6 * 3600,
          windows: [
            { label: 'Weekly', left: 97, resets_at: now + 2 * 86400, reset_since: false },
            { label: '5-hour', left: 100, resets_at: now - 1800, reset_since: true },
          ], untouched: [] },
        { id: 'agy', name: 'Antigravity', plan: '', as_of: now - 120,
          windows: [
            { label: 'Weekly · Gemini', left: 6, resets_at: now + 2 * 86400, reset_since: false },
            { label: 'Weekly · Claude & GPT', left: 99, resets_at: now + 3 * 86400, reset_since: false },
          ], untouched: ['5-hour · Gemini', '5-hour · Claude & GPT'] },
      ],
    }
  },
  'chat.where': () => ({ chat_id: '3f2a9c1e-1111-4222-8333-444455556666', folder: '/home/jdoe/thesis' }),
  'chat.screen': ({ session }: { session: string }): Screen => codex(session)
    ? { busy: false, mode: 'ask', ask: null, ready: true, box: true, draft: '', using: { model: 'GPT-X', effort: 'medium' } }
    : { busy: Date.now() < busyUntil, mode, ask: answered ? null : ASK, agents: [
      { kind: 'fork', task: 'Reading the timings of the last runs', time: '1m 37s', tokens: '↓ 64.5k tokens' },
      { kind: 'Explore', task: 'Looking for where the batch size is set', time: '42s', tokens: '↓ 12.1k tokens' }] },
  'chat.key': ({ key }: { key: string }) => { if (/^[1-3]$/.test(key)) answered = key; return { pressed: true } },
  'chat.answer': () => ({ pressed: true, sent: true }),
  'chat.send': ({ text, session }: { text: string; session: string }) => {
    if (!codex(session)) say(text)
    return { replaced: false }
  },
  'chat.stop': () => ({ stopped: false }),
  // Restart: asks first while the demo's Claude replies, then goes on with the same chat
  'tools.agent_restart': ({ force }: { force?: boolean }) => {
    if (Date.now() < busyUntil && !force) return { restarted: false, busy: true }
    busyUntil = 0
    return { restarted: true, resumed: true }
  },
  'chat.clear': () => ({ cleared: false }),
  'chat.close_menu': () => ({ closed: false }),
  'chat.mode': ({ mode: m }: { mode: Screen['mode'] }): Screen => { mode = m || mode; return { busy: false, mode, ask: answered ? null : ASK } },
}
