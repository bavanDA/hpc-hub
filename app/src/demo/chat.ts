// Demo data for the Chat view of a Claude tab: a made-up conversation, and a question waiting for an answer.
import { FIG1, FIG2, FIG3D } from './pictures'
import { FIGURE_ANSWER, FIGURE_ANSWER2, FIGURE_ASK, FIGURE_ASK2, PLAN_AGY, PLAN_CHATGPT, QUESTION, READ_ANSWER, READ_ANSWER2, READ_ASK, READ_ASK2 } from './real'
import { footOf, rowsOf } from './tui'
import type { ChatEvent, ReadAnswer, Screen } from '../components/chat/model'

const CWD = '/home/jdoe/heatwave'
const FILE = '~/.claude/projects/-home-jdoe-heatwave/3f2a9c1e-0000-4000-8000-000000000001.jsonl'

const EVENTS: ChatEvent[] = [
  { kind: 'user', id: 'u1', text: `I want to predict heat waves 10 days ahead for 312 US cities. Before you write any code, make a plan with me.

Start from this paper: Lopez-Gomez et al. (2023), Global Extreme Heat Forecasting Using Neural Weather Models, arXiv 2205.10972. They got better heat wave forecasts by training with a loss that cares more about extremes than mean squared error does. I want to know if that also works for single cities.

Goal: beat the persistence forecast (tomorrow is like today) by at least 15% on CRPS, averaged over all cities.
Data: ERA5 for 1980 to 2025 in /project/mygroup/era5 (3.1 TB, read only) and station records in data/stations.csv.
Limits: one GPU, 12 hours per run, 2,000 SU for the whole project.
Rule: 2021 to 2025 is only for the final test. Don't look at it before that.

Ask ChatGPT and Antigravity for their ideas too, without showing them yours. I want to see where you disagree. Then give me one plan.` },
  { kind: 'tool', id: 't0', name: 'WebFetch', input: { url: 'https://arxiv.org/abs/2205.10972', prompt: 'Data split, loss functions, baselines' } },
  { kind: 'result', id: 'r0', tool: 't0', error: false, text: 'Split by year: train 1979 to 2012, validate 2013 to 2016, test 2017 to 2021.\nLosses: mean squared error, and exponential losses that weigh extremes more.\nBaselines: persistence and the ECMWF control forecast.\nResolution about 200 km, 1 to 28 days ahead.' },
  { kind: 'text', id: 'a1', text: "The paper works on a grid of about 200 km, so it can't tell two nearby cities apart. That is the gap your project can fill. I'll write the question down once, so all of us answer the same one. Then I'll ask both of them and compare." },
  { kind: 'tool', id: 't1', name: 'Write', input: { file_path: `${CWD}/question.md`, content: QUESTION } },
  { kind: 'result', id: 'r1', tool: 't1', error: false, text: 'File created.' },
  { kind: 'tool', id: 't2', name: 'Bash', input: { command: 'codex exec -s read-only "$(cat question.md)"', description: 'Ask ChatGPT' } },
  { kind: 'result', id: 'r2', tool: 't2', error: false, text: PLAN_CHATGPT },
  { kind: 'tool', id: 't3', name: 'Bash', input: { command: 'agy --sandbox -p "$(cat question.md)"', description: 'Ask Antigravity' } },
  { kind: 'result', id: 'r3', tool: 't3', error: false, text: PLAN_AGY },
  { kind: 'text', id: 'a2', text: `Here is where we agree and where we don't:

| | ChatGPT | Antigravity | Me |
|---|---|---|---|
| Model | one small network for all cities | small CNN on North America maps | **boosting first**, a network must beat it |
| Train, tune | 1980-2015, 2016-2020 | 1980-2014, 2015-2020 | **1980-2015, 2016-2020** |
| Biggest risk | a good average hides bad heat waves | the extreme loss makes normal days too hot | both are real |
| First test | 12 cities, both losses | 10 cities, summer only | **12 cities, summer, both losses** |
| Your goal | also beat the seasonal climate | drop persistence, it is too easy | **they are right** |

They didn't see each other's answer, and both say your goal is too easy: 10 days ahead, "like today" is a weak forecast. I had missed that. We should compare with climatology, the usual temperature for that date.

**Plan**
1. Make a small copy of ERA5 for North America, instead of reading 3.1 TB in every run.
2. Score persistence and climatology first. Every model has to beat both.
3. Define a heat wave as ChatGPT says: 3 days in a row above the city's 95th percentile, from training years only. Score it separately.
4. Boosting on 12 cities, once with the plain loss and once with the extreme one. Check normal days too, for Antigravity's risk.
5. Stop and talk if the extreme loss doesn't help heat waves. Else all 312 cities, then the network.
6. Open 2021 to 2025 once, at the end.

Do you want to change the goal to climatology?` },
  { kind: 'user', id: 'u2', text: 'Yes, change it: beat climatology by 10%, and score heat wave days separately. Start with the small run.' },
  { kind: 'text', id: 'a3', text: 'The year 2025 is missing from the ERA5 folder. The download asks for your Copernicus key, so please run this yourself in a terminal:\n```bash\npython data/get_era5.py --year 2025\n```\nThe small run doesn\'t need it, so I\'ll go on.' },
  { kind: 'tool', id: 't4', name: 'TodoWrite', input: { todos: [
    { content: 'Make the small copy of ERA5', status: 'completed' }, { content: 'Score persistence and climatology', status: 'completed' },
    { content: 'Boosting on 12 cities, both losses', status: 'in_progress' }, { content: 'Decide: go on or stop', status: 'pending' }] } },
  { kind: 'tool', id: 't5', name: 'Bash', input: { command: 'sbatch run_small.slurm', description: 'Train on 12 cities, about 40 minutes' } },
]

const USING = { model: 'claude-opus-5-6', effort: 'low' }
let answered = ''
let mode: Screen['mode'] = 'ask'
// what you send in the demo: in the chat a moment later, as from Claude's file, and a short answer after it
const saidIn: Record<string, ChatEvent[]> = {}
const saidTo = (key: string) => saidIn[key] ??= []
const said = saidTo('claude')
let busyUntil = 0

function say(text: string, key = 'claude', who = 'Claude') {
  const said = saidTo(key)
  if (text.trim().startsWith('/')) return
  const n = said.length
  setTimeout(() => said.push({ kind: 'user', id: `d${n}`, text: text.trim() }), 1200)
  if (key === 'claude') busyUntil = Date.now() + 3500
  setTimeout(() => said.push({ kind: 'text', id: `d${n}-a`,
    text: 'This is the demo, so nothing ran. On a cluster ' + who + ' would answer here.' }), 3500)
}

const ASK = { id: 'demo', question: 'Do you want to proceed?', detail: 'Bash command\n\n  sbatch run_small.slurm\n  Train on 12 cities, about 40 minutes',
  permission: true, options: [{ key: '1', label: 'Yes' },
    { key: '2', label: `Yes, and don't ask again for sbatch commands in ${CWD}` },
    { key: '3', label: 'No, and tell Claude what to do differently (esc)' }] }

function read({ offset }: { offset: number }): ReadAnswer {
  const after: ChatEvent[] = answered === '3' ? [{ kind: 'result', id: 'r5', tool: 't5', error: true, text: 'You said no.' }]
    : answered ? [{ kind: 'result', id: 'r5', tool: 't5', error: false, text: 'Submitted batch job 1606417' },
      { kind: 'text', id: 'a4', text: 'Submitted as job 1606417. The scores to beat on these 12 cities:\n\n| Forecast | CRPS, day 10 | Heat waves found |\n|---|---:|---:|\n| Persistence | 3.41 | 12% |\n| Climatology | 2.87 | 0% |\n\nThis shows why the goal had to change: 15% better than persistence is 2.90, and climatology alone is already better than that, without ever finding a heat wave. I\'ll look at the run when it ends.' }] : []
  if (offset >= 0 && !after.length && !said.length) return { file: FILE, offset, size: offset, trimmed: false, cwd: CWD, events: [], now: USING }
  return { file: FILE, offset: 9000 + after.length + said.length, size: 9000, trimmed: false, cwd: CWD, now: USING,
    events: [...EVENTS, ...after, ...said] }
}

// The other tabs' chats: ChatGPT helps read a paper, Antigravity draws a figure (their own words: real.ts)
const READING: ChatEvent[] = [
  { kind: 'user', id: 'um-1', text: `${READ_ASK} ${FIG1}` },
  { kind: 'tool', id: 'exec-1', name: 'Bash', input: { command: 'rg -n -i "mesh|autoregress|encoder|decoder" graphcast.txt' } },
  { kind: 'result', id: 'exec-1-r', tool: 'exec-1', error: false, text: 'GraphCast: Learning skillful medium-range global weather forecasting\n(The rest is left out in the demo.)' },
  { kind: 'text', id: 'msg-1', text: READ_ANSWER },
  { kind: 'user', id: 'um-2', text: READ_ASK2 },
  { kind: 'text', id: 'msg-2', text: READ_ANSWER2 },
]
const FIGURE: ChatEvent[] = [
  { kind: 'user', id: 'g1', text: `${FIGURE_ASK} ${FIG2} ${FIG3D}` },
  { kind: 'tool', id: 'gt1', name: 'Write', input: { file_path: 'fig2_skill.py', content: '"""Plot Figure 2: CRPS skill and normalized difference from baseline (GraphCast Fig. 2 style)."""\n' } },
  { kind: 'result', id: 'gr1', tool: 'gt1', error: false, text: 'File created.' },
  { kind: 'text', id: 'g2', text: FIGURE_ANSWER },
  { kind: 'user', id: 'g3', text: FIGURE_ASK2 },
  { kind: 'tool', id: 'gt2', name: 'Edit', input: { file_path: 'fig2_skill.py', old_string: '"label": "Boosting",', new_string: '"label": "Boosting (example)",' } },
  { kind: 'result', id: 'gr2', tool: 'gt2', error: false, text: 'File updated.' },
  { kind: 'text', id: 'g4', text: FIGURE_ANSWER2 },
]
type Other = { file: string; cwd: string; events: ChatEvent[]; model: string; effort: string }
const OTHERS: Record<string, Other> = {
  codex: { file: '~/.codex/sessions/rollout-demo.jsonl', cwd: '/home/jdoe/paper-reading', events: READING, model: 'GPT-6.3-Astra', effort: 'medium' },
  agy: { file: '~/.gemini/antigravity-cli/demo.jsonl', cwd: `${CWD}/figures`, events: FIGURE, model: 'Gemini Neon', effort: 'high' },
}
const agentOf = (session: string) => /^hpchub-(codex|agy)-/.exec(session)?.[1] ?? ''
const other = (session: string): Other | undefined => OTHERS[agentOf(session)]
const otherRead = (o: Other, key: string, offset: number): ReadAnswer => {
  const said = saidTo(key), size = 4000 + said.length
  return { file: o.file, offset: size, size: 4000, trimmed: false, cwd: o.cwd, events: offset === size ? [] : [...o.events, ...said] }
}

/** A tab's whole chat as its terminal shows it (terminal_history.ts reads it too). */
export function chatRows(session: string, cols: number): string[] | null {
  const o = other(session)
  if (o) return rowsOf(agentOf(session), otherRead(o, agentOf(session), -1).events ?? [], o.cwd, cols)
  return session === 'hpchub-claude-123456-3f2a9c1e' ? rowsOf('claude', read({ offset: -1 }).events ?? [], CWD, cols) : null
}

function terminal({ session, cols, typed }: { session: string; cols: number; typed: string }) {
  const o = other(session), agent = agentOf(session) || 'claude'
  const ask = o || answered ? null : ASK
  const foot = footOf(agent, cols, o ? `${o.model} · ${o.effort}` : 'Opus 5.6 · low effort', ask, typed)
  return { text: [...(chatRows(session, cols) ?? []), ...foot.rows].join('\r\n'), up: foot.up, right: foot.right, asks: !!ask }
}

// The names, levels and notes as the agents list them themselves (2027-01-01)
const GPT_NOTES: Record<string, string> = {
  low: 'Fast responses with lighter reasoning', medium: 'Balances speed and reasoning depth for everyday tasks',
  high: 'Greater reasoning depth for complex problems', xhigh: 'Extra high reasoning depth for complex problems',
  max: 'Maximum reasoning depth for the hardest problems', ultra: 'Maximum reasoning with automatic task delegation',
  persistent: 'Keep working on long-running tasks',
}
const GPT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra']
const gpt = (name: string, note: string, start: string, levels = GPT_LEVELS) =>
  ({ slug: name.toLowerCase().replace(' ', '-'), name, note, default: start, efforts: levels.map((value) => ({ value, note: GPT_NOTES[value] })) })
const leveled = (slug: string, name: string, levels = ['low', 'medium', 'high']) =>
  ({ slug, name, default: 'high', efforts: levels.map((value) => ({ value, slug: `${slug}-${value}` })) })

export const answers: Record<string, unknown> = {
  'demo.terminal': terminal,
  'chat.read': (a: { session: string; offset: number }) => {
    const o = other(a.session)
    return o ? otherRead(o, agentOf(a.session), a.offset) : read(a)
  },
  'chat.elsewhere': () => ({ ago: null }),
  'chat.read_before': () => ({ start: 0, trimmed: false, events: [], links: [] }),  // the demo chat is whole
  'chat.codex_models': () => [
    gpt('GPT-6.3-Astra', 'Our most capable and intuitive model.', 'low', [...GPT_LEVELS, 'persistent']),
    gpt('GPT-6.2-Astra', 'Previous generation model for complex coding and professional work.', 'low'),
    gpt('GPT-6.2-Sol', 'Fast, go-to model for coding and everyday work.', 'low'),
    gpt('GPT-6.1 Terra', 'Efficient model that excels at visual understanding and computer use.', 'low'),
    gpt('GPT-6.1-Sol', 'Previous generation model for coding and everyday work.', 'low'),
    gpt('GPT-6-Astra', 'Previous generation model for complex coding and professional work.', 'low'),
    gpt('GPT-6-Sol', 'Legacy model for coding and everyday work.', 'medium'),
    gpt('GPT-6-Luna', 'Fast and affordable model for easier tasks.', 'medium', GPT_LEVELS.slice(0, 5)),
    gpt('GPT-5.6-Luna', 'Legacy fast model for simpler tasks.', 'medium', GPT_LEVELS.slice(0, 5)),
  ],
  'chat.agy_models': () => [
    leveled('gemini-4-neon', 'Gemini Neon', ['low', 'medium', 'high', 'xhigh']),
    leveled('gemini-4-carbon', 'Gemini Carbon'),
    leveled('gemini-helium', 'Gemini Helium', ['low', 'medium', 'high', 'xhigh']),
    leveled('gemini-4-hydrogen', 'Gemini Hydrogen', ['low', 'medium', 'high', 'xhigh']),
    leveled('claude-opus-5-5', 'Claude Opus 5.5'),
    leveled('claude-sonnet-5-5', 'Claude Sonnet 5.5'),
  ],
  'chat.cursor_models': () => [
    { slug: 'auto', name: 'Auto', default: '', efforts: [] },
    { slug: 'composer-2.5', name: 'Composer 2.5', default: '', efforts: [] },
    leveled('claude-opus-5-6', 'Claude Opus 5.6', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('claude-sonnet-5-6', 'Claude Sonnet 5.6', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('claude-haiku-5-5-thinking', 'Claude Haiku 5.5', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('claude-fable-5-2', 'Claude Fable 5.2 1M (NO ZDR)', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('gpt-6.3-astra', 'GPT-6.3 Astra', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('gpt-6.2-sol', 'GPT-6.2 Sol', ['low', 'medium', 'high', 'xhigh', 'max']),
    leveled('gemini-4-neon', 'Gemini Neon', ['low', 'medium', 'high', 'xhigh']),
    leveled('gemini-3.8-flash', 'Gemini 3.8 Flash'),
    leveled('grok-4.7', 'Grok 4.7', ['low', 'medium', 'high', 'xhigh']),
    leveled('kimi-k3', 'Kimi K3', ['low', 'high', 'max']),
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
  'chat.where': () => ({ chat_id: '3f2a9c1e-1111-4222-8333-444455556666', folder: '/home/jdoe/heatwave' }),
  'chat.screen': ({ session }: { session: string }): Screen => other(session)
    ? { busy: false, mode: 'ask', ask: null, ready: true, box: true, draft: '', using: { model: other(session)!.model, effort: other(session)!.effort } }
    : { busy: Date.now() < busyUntil, mode, ask: answered ? null : ASK, agents: [
      { kind: 'fork', task: 'Checking that no script opens 2021 to 2025', time: '1m 37s', tokens: '↓ 64.5k tokens' },
      { kind: 'Explore', task: 'Reading the station records for gaps', time: '42s', tokens: '↓ 12.1k tokens' }] },
  'chat.key': ({ key }: { key: string }) => { if (/^[1-3]$/.test(key)) answered = key; return { pressed: true } },
  'chat.answer': () => ({ pressed: true, sent: true }),
  'chat.send': ({ text, session }: { text: string; session: string }) => {
    say(text, agentOf(session) || 'claude', { codex: 'ChatGPT', agy: 'Antigravity' }[agentOf(session)] ?? 'Claude')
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
