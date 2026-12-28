import { t, tn } from '../../i18n'

// The Chat view's data: what chat.read sends (hpc_hub/agents/chat_view.py for Claude, chat_codex.py for ChatGPT, all
// in one shape: chat_agents.py) turned into what the view draws. Every string here came from the cluster: it is
// shown as text, never as HTML.

// line: the conversation line it came from (links say which line came before which: see onBranch in state.ts)
export type ChatEvent = (
  | { kind: 'user' | 'text' | 'command' | 'note'; id: string; text: string; hook?: Hook; warn?: boolean
    signIn?: boolean }  // signIn: Claude's own error that its sign-in expired (signIn.ts)
  | { kind: 'tool'; id: string; name: string; input: Record<string, unknown> }
  | { kind: 'result'; id: string; tool: string; text: string; error: boolean }) & { line?: string }

/** The tab began another chat in which nothing is said yet, or it can't be told which chat it shows. */
export type Apart = 'new' | 'unsure'
export type ReadAnswer = { waiting?: boolean; unknown?: boolean; apart?: Apart; file?: string; offset?: number; size?: number
  start?: number  // the byte the earliest line of the read begins at: 0 once the file's start is held
  trimmed?: boolean; reset?: boolean; cwd?: string; events?: ChatEvent[]; links?: [string, string][]
  now?: { model?: string; effort?: string } }  // what Claude's latest answer in this read used

/** chat.read_before: the piece before the earliest line the view holds, for a scroll to its top. */
export type BeforeAnswer = { start: number; trimmed: boolean; events: ChatEvent[]; links: [string, string][] }

export type Ask = { id?: string; question: string; detail: string; permission: boolean  // id: goes back with the
  // answer (none from a backend of before)
  options: { key: string; label: string
    checked?: boolean  // several may be picked: is this one?
    done?: boolean  // sends what is picked (Submit, Next)
    type?: boolean  // takes words of your own
    look?: boolean }[]  // a Yes to something that isn't all here (cut): the terminal first
  cut?: number  // lines of it that are missing here (-1: some)
  menu?: boolean; signIn?: boolean }  // menu: one of the agent's own (/auto-mode-setup, /config) only the terminal
// can work; signIn: Claude's sign-in, done in the terminal (signIn.ts)
/** One of Claude's own agents at work, as listed under its box (chat_view.working_agents). */
export type AgentAtWork = { kind: string; task: string; time: string; tokens: string }
export type Screen = { busy: boolean; mode: Mode | 'bypass' | 'dontAsk' | '';  // '': a question or a notice hides it
  ask: Ask | null; gone?: boolean
  ended?: boolean  // the agent has ended, and its session goes on with the shell it left
  background?: boolean  // a shell command runs now that Ctrl+B sends to the background
  ready?: boolean  // false while Claude is starting: no input box yet
  lost?: boolean  // it runs, but its input box can't be told on its screen: only the terminal shows it
  box?: boolean  // Claude's input box shows (no question or menu in its place)
  agents?: AgentAtWork[]
  draft?: string
  warning?: string  // usage/rate-limit warning visible on the agent's terminal screen
  using?: { model?: string; effort?: string } }  // ChatGPT: the model and reasoning level under its box  // what is in that box, not sent: a message Claude gave back when stopped, or one gone back to

/** Claude is still starting: nothing to answer or switch yet (2026-11-20 report: nothing said so). */
export const starting = (s: Screen | null) => !!s && s.ready === false && !s.ask && !s.gone && !s.ended
/** The agent's screen once its session is over (it ended, or went with its node). The last look stays as it was,
 * and nothing looks again: so it said "working", with Stop, a question to answer or text in its box, for an agent
 * that is no longer there (2026-12-06 report: an ended chat read as a lost connection). Over: at rest. */
export const atRest = (s: Screen | null, over: boolean): Screen | null =>
  s && over ? { ...s, busy: false, background: false, ask: null, draft: '', ...(s.warning ? { warning: '' } : {}) } : s
export type Mode = 'ask' | 'edits' | 'plan' | 'auto'
/** Modes Claude can be started in that the view names but never switches to. */
export const OTHER_MODES: Record<string, { label: () => string; note: (who: string) => string; warn?: boolean }> = {
  bypass: { label: () => t('terminals.chat.mode.bypass.label'), note: (who) => t('terminals.chat.mode.bypass.note', { who }), warn: true },
  dontAsk: { label: () => t('terminals.chat.mode.dontAsk.label'), note: (who) => t('terminals.chat.mode.dontAsk.note', { who }) },
}

export type DiffLine = { kind: 'same' | 'del' | 'add'; text: string }
export type Todo = { text: string; status: 'pending' | 'in_progress' | 'completed' }

export type Item =
  | { kind: 'user' | 'text' | 'command' | 'note'; id: string; text: string
      again?: boolean  // yours, stopped before Claude answered and sent again just below
      hook?: Hook
      warn?: boolean }
  | { kind: 'tool'; id: string; name: string; verb: string; target: string; detail: string
      code?: string  // a command whose first line, cut to one row, doesn't say it all: whole
      plan?: string  // Claude's plan, as Markdown
      diff: DiffLine[] | null; todos: Todo[] | null; result: string | null; error: boolean }

const str = (v: unknown) => typeof v === 'string' ? v : v === undefined || v === null ? '' : JSON.stringify(v)

/** A path as short as it stays clear: inside the chat's folder, relative to it. */
export function shortPath(path: string, cwd = ''): string {
  if (cwd && path.startsWith(cwd.replace(/\/$/, '') + '/')) return path.slice(cwd.replace(/\/$/, '').length + 1)
  return path
}

/** Lines removed, then added: Claude's edits as a before and after. */
export function diff(before: string, after: string): DiffLine[] {
  const a = before.split('\n'), b = after.split('\n')
  let start = 0
  while (start < a.length && start < b.length && a[start] === b[start]) start++
  let endA = a.length, endB = b.length
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB-- }
  return [
    ...a.slice(Math.max(0, start - 2), start).map((text) => ({ kind: 'same' as const, text })),
    ...a.slice(start, endA).map((text) => ({ kind: 'del' as const, text })),
    ...b.slice(start, endB).map((text) => ({ kind: 'add' as const, text })),
    ...a.slice(endA, endA + 2).map((text) => ({ kind: 'same' as const, text })),
  ]
}

/** A unified diff's hunks (Codex's edits: "@@ -3,2 +3,2 @@", then " same", "-gone", "+new") as lines to draw. */
export function hunks(text: string): DiffLine[] {
  const out: DiffLine[] = []
  for (const line of text.split('\n')) {
    if (line.startsWith('@@')) { if (out.length) out.push({ kind: 'same', text: '⋯' }); continue }  // the next hunk
    if (line.startsWith('\\')) continue  // "\ No newline at end of file"
    if (line.startsWith('+')) out.push({ kind: 'add', text: line.slice(1) })
    else if (line.startsWith('-')) out.push({ kind: 'del', text: line.slice(1) })
    else if (line) out.push({ kind: 'same', text: line.slice(1) })
  }
  return out
}

const ONE_ROW = 60  // characters of a command sure to show in a closed card

/** How a tool call reads in a card: its verb, what it worked on, and a line more. */
export function describe(name: string, input: Record<string, unknown>, cwd = ''):
  { verb: string; target: string; detail: string; code?: string; plan?: string; diff: DiffLine[] | null; todos: Todo[] | null } {
  const path = shortPath(str(input.file_path ?? input.notebook_path ?? input.path), cwd)
  const plain = { detail: '', diff: null, todos: null }
  switch (name) {
    case 'Read': return { ...plain, verb: t('terminals.chat.tool.read'), target: path }
    case 'Write': {
      const lines = str(input.content).split('\n')
      return { ...plain, verb: t('terminals.chat.tool.wrote'), target: path, detail: tn('terminals.chat.tool.lines', lines.length),
        diff: lines.slice(0, 40).map((text) => ({ kind: 'add' as const, text })) }
    }
    case 'Edit': return { ...plain, verb: t('terminals.chat.tool.edited'), target: path, diff: diff(str(input.old_string), str(input.new_string)) }
    case 'MultiEdit': {
      const edits = Array.isArray(input.edits) ? input.edits as Record<string, unknown>[] : []
      return { ...plain, verb: t('terminals.chat.tool.edited'), target: path, detail: tn('terminals.chat.tool.changes', edits.length),
        diff: edits.flatMap((e) => diff(str(e.old_string), str(e.new_string))) }
    }
    case 'Bash': {
      const code = str(input.command).trim(), target = code.split('\n')[0]
      return { ...plain, verb: t('terminals.chat.tool.ran'), target, detail: str(input.description),
        ...(code !== target || code.length > ONE_ROW ? { code } : {}) }
    }
    case 'ExitPlanMode': {
      const plan = str(input.plan).trim()
      if (plan) return { ...plain, verb: t('terminals.chat.tool.planned'), target: plan.split('\n')[0].replace(/^#+\s*|\*\*/g, '').slice(0, 120), plan }
      break
    }
    case 'Grep': return { ...plain, verb: t('terminals.chat.tool.searchedFor'), target: str(input.pattern), detail: path }
    case 'Glob': return { ...plain, verb: t('terminals.chat.tool.lookedFor'), target: str(input.pattern), detail: path }
    case 'WebFetch': return { ...plain, verb: t('terminals.chat.tool.read'), target: str(input.url) }
    case 'WebSearch': return { ...plain, verb: t('terminals.chat.tool.searchedWeb'), target: str(input.query) }
    case 'Task': case 'Agent': return { ...plain, verb: t('terminals.chat.tool.askedHelper'), target: str(input.description) }
    case 'Patch': {  // ChatGPT's file changes: added with its content, updated with its hunks, or deleted
      const moved = input.move_path ? t('terminals.chat.tool.movedTo', { path: shortPath(str(input.move_path), cwd) }) : ''
      if (input.change === 'delete') return { ...plain, verb: t('terminals.chat.tool.deleted'), target: path, detail: moved }
      if (input.change === 'add') {
        const lines = str(input.content).replace(/\n$/, '').split('\n')
        return { ...plain, verb: t('terminals.chat.tool.wrote'), target: path, detail: tn('terminals.chat.tool.lines', lines.length),
          diff: lines.slice(0, 40).map((text) => ({ kind: 'add' as const, text })) }
      }
      return { ...plain, verb: t('terminals.chat.tool.edited'), target: path, detail: moved, diff: input.diff ? hunks(str(input.diff)) : null }
    }
    case 'Thinking': {  // a summary of the agent's reasoning, when it writes one
      const text = str(input.text)
      return { ...plain, verb: t('terminals.chat.tool.thought'), target: text.split('\n')[0].replace(/\*\*/g, '').slice(0, 120), detail: text }
    }
    case 'TodoWrite': {
      const todos = (Array.isArray(input.todos) ? input.todos : []) as Record<string, unknown>[]
      return { ...plain, verb: t('terminals.chat.tool.toDo'), target: '', todos: todos.map((td) => ({ text: str(td.content),
        status: (['pending', 'in_progress', 'completed'].includes(str(td.status)) ? td.status : 'pending') as Todo['status'] })) }
    }
  }
  return { ...plain, verb: name.replace(/^mcp__\w+__/, ''), target: '', detail: Object.entries(input).map(([k, v]) => `${k}: ${str(v)}`).join('\n') }
}

// The view works items out again on every read of the chat (every 1.5 s): a tool call already seen keeps its card's
// diff and to-do list, the same arrays as before, so its card can tell nothing changed and isn't drawn again
type Described = ReturnType<typeof describe>
const describedOnce = new WeakMap<object, { cwd: string; d: Described }>()
function described(e: ChatEvent & { kind: 'tool' }, cwd: string): Described {
  const was = describedOnce.get(e)
  if (was && was.cwd === cwd) return was.d
  const d = describe(e.name, e.input, cwd)
  describedOnce.set(e, { cwd, d })
  return d
}

/** Are two items drawn the same? The chat's rows are drawn again only when this says no. */
export function sameItem(a: Item, b: Item): boolean {
  if (a === b) return true
  if (a.kind !== b.kind || a.id !== b.id) return false
  if (a.kind === 'tool' && b.kind === 'tool') {
    return a.name === b.name && a.verb === b.verb && a.target === b.target && a.detail === b.detail && a.code === b.code && a.plan === b.plan
      && a.diff === b.diff && a.todos === b.todos && a.result === b.result && a.error === b.error
  }
  return a.kind !== 'tool' && b.kind !== 'tool' && a.text === b.text && !!a.again === !!b.again && !!a.warn === !!b.warn
}

/** What copying an item gives when it is not in the page (Rows.tsx): its words, a tool's card as it shows closed. */
export const itemText = (it: Item): string => it.kind !== 'tool' ? it.text
  : [it.verb, it.target, it.plan ? `\n${it.plan}` : '', ...(it.todos ?? []).map((x) => `\n${x.text}`)].filter(Boolean).join(' ')

/** A note that a hook in Claude's setup refused something (chat_view.py _blocked): "message" when it was your
 * message. The backend marks it, as its words come in the app's language; a backend before that only said it in
 * English, starting with one of these. */
export type Hook = 'message' | 'other'
export const HOOK_NOTE = "Your message wasn't sent: a hook in your Claude setup blocked it."
const hookOf = (n: { text: string; hook?: Hook }): Hook | undefined => n.hook
  ?? (n.text.startsWith(HOOK_NOTE) ? 'message' : n.text.startsWith('A hook in your Claude setup blocked') ? 'other' : undefined)
export const isHookNote = (n: { text: string; hook?: Hook }) => hookOf(n) !== undefined

/** Did a hook refuse your last message (the last thing in the chat says so)? Claude put it back in its box. */
export const hookBlocked = (events: ChatEvent[]) => {
  const last = events.at(-1)
  return last?.kind === 'note' && hookOf(last) === 'message'
}

/** What is in the agent's box (given) when your message may take its place there, or '': only a text that Chat put
 * into your box to edit, and that the agent gave back or your message still holds. Anything else you wrote there stays. */
export function takesPlaceOf(given: string, editing: string, message: string, back: boolean): string {
  const flat = (s: string) => s.replace(/\s+/g, ' ').trim()
  if (!given || (given !== editing && flat(message) !== flat(given))) return ''
  return back || flat(message).includes(flat(given)) ? given : ''
}

/** Is what sits in the agent's input box your last message, given back unsent (you stopped it before it took it)?
 * Otherwise it was typed there some other way: in the terminal, a stray key, a 5 on a Persian keyboard (2026-11-30). */
export function gaveBack(events: ChatEvent[], draft: string): boolean {
  const last = events.filter((e) => e.kind !== 'note').at(-1)
  return !!draft.trim() && last?.kind === 'user' && last.text.trim() === draft.trim()
}

/** The events so far as the view's items: each tool call with its result folded into it. With draft (what sits in
 * Claude's input box), a last message of yours with the same text is left out: Claude gave it back, unsent. With
 * links (line -> the line it hangs from), a message of yours followed by another from the same line, nothing from
 * Claude between, is marked again: stopped before an answer and sent again, edited or run into the next. Nothing is
 * ever left out for that (2026-11-22: Claude hangs lines off its bookkeeping too, so wider guesses lost messages). */
export function items(events: ChatEvent[], cwd = '', draft = '', links: Record<string, string> = {}): Item[] {
  const out: Item[] = []
  const tools = new Map<string, Item & { kind: 'tool' }>()
  let mine: (Item & { kind: 'user' }) | null = null  // your last message, while nothing from Claude came after it
  let mineLine = ''
  for (const e of events) {
    if (e.kind === 'user') {
      const from = e.line ? links[e.line] : undefined
      if (mine && from !== undefined && links[mineLine] === from) mine.again = true
    }
    if (e.kind === 'tool') {
      const t = { kind: 'tool' as const, id: e.id, name: e.name, ...described(e, cwd), result: null, error: false }
      tools.set(e.id, t)
      out.push(t)
    } else if (e.kind === 'result') {
      const t = tools.get(e.tool)
      if (t) { t.result = e.text; t.error = e.error }
    } else {
      const item = { kind: e.kind, id: e.id, text: e.text, ...(e.kind === 'note' && e.hook ? { hook: e.hook } : {}),
        ...(e.kind === 'note' && e.warn ? { warn: true } : {}), ...(e.signIn ? { signIn: true } : {}) }
      out.push(item)
      if (e.kind === 'user') { mine = item as Item & { kind: 'user' }; mineLine = e.line ?? ''; continue }
    }
    if (e.kind !== 'note') mine = null
  }
  const last = out.at(-1)
  if (draft.trim() && last?.kind === 'user' && last.text.trim() === draft.trim()) out.pop()
  return out
}

// What an agent wrote is drawn by the Markdown page (markdown/MarkdownView.tsx), as Markdown files are.

// The lists' words are getters: read from the text when shown, not once when this file loads.

export const MODELS = [
  { value: 'fable', label: 'Fable', get note() { return t('terminals.chat.model.fable') } },
  { value: 'opus', label: 'Opus 5.6', get note() { return t('terminals.chat.model.opus') } },
  { value: 'sonnet', label: 'Sonnet 5.6', get note() { return t('terminals.chat.model.sonnet') } },
  { value: 'haiku', label: 'Haiku 5.5', get note() { return t('terminals.chat.model.haiku') } },
]

export const EFFORTS = [
  { value: 'low', get label() { return t('terminals.chat.level.low') }, get note() { return t('terminals.chat.effort.low') } },
  { value: 'medium', get label() { return t('terminals.chat.level.medium') }, get note() { return t('terminals.chat.effort.medium') } },
  { value: 'high', get label() { return t('terminals.chat.level.high') }, get note() { return t('terminals.chat.effort.high') } },
  { value: 'xhigh', get label() { return t('terminals.chat.level.xhigh') }, get note() { return t('terminals.chat.effort.xhigh') } },
  { value: 'max', get label() { return t('terminals.chat.level.max') }, get note() { return t('terminals.chat.effort.max') } },
]

export const MODES: { value: Mode; label: string; note: string }[] = [
  { value: 'ask', get label() { return t('terminals.chat.mode.ask.label') }, get note() { return t('terminals.chat.mode.ask.note') } },
  { value: 'edits', get label() { return t('terminals.chat.mode.edits.label') }, get note() { return t('terminals.chat.mode.edits.note') } },
  { value: 'plan', get label() { return t('terminals.chat.mode.plan.label') }, get note() { return t('terminals.chat.mode.plan.note') } },
  { value: 'auto', get label() { return t('terminals.chat.mode.auto.label') }, get note() { return t('terminals.chat.mode.auto.note') } },
]

// now: shows in the chat (false: opens a menu, or shows only in the terminal); newChat: starts a new chat file;
// card: opens the Usage card here, and nothing is sent
export type Command = { name: string; note: string; now: boolean; newChat?: boolean; card?: boolean }

export const COMMANDS: Command[] = [
  { name: '/compact', get note() { return t('terminals.chat.command.compact') }, now: true },
  { name: '/clear', get note() { return t('terminals.chat.command.startFresh') }, now: true, newChat: true },
  { name: '/usage', get note() { return t('terminals.chat.command.usage') }, now: true, card: true },
  // another name for Claude's own /usage page, which only the terminal shows
  { name: '/cost', get note() { return t('terminals.chat.command.cost') }, now: false },
  { name: '/context', get note() { return t('terminals.chat.command.context') }, now: true },
  { name: '/model', get note() { return t('terminals.chat.command.model') }, now: false },
  { name: '/effort', get note() { return t('terminals.chat.command.effort') }, now: false },
]

// ChatGPT's (Codex's) own: /status, /diff and /model show only in its terminal
export const CODEX_COMMANDS: Command[] = [
  { name: '/compact', get note() { return t('terminals.chat.command.compact') }, now: true },
  { name: '/new', get note() { return t('terminals.chat.command.newChat') }, now: true, newChat: true },
  { name: '/usage', get note() { return t('terminals.chat.command.usage') }, now: true, card: true },
  { name: '/init', get note() { return t('terminals.chat.command.init') }, now: true },
  { name: '/status', get note() { return t('terminals.chat.command.status') }, now: false },
  { name: '/diff', get note() { return t('terminals.chat.command.diff') }, now: false },
  { name: '/model', get note() { return t('terminals.chat.command.modelEffort') }, now: false },
]

// Antigravity's (agy's) own: /clear starts a new chat (the server follows it in agy's log), /model and /diff show
// only in its terminal
export const AGY_COMMANDS: Command[] = [
  { name: '/clear', get note() { return t('terminals.chat.command.newChat') }, now: true, newChat: true },
  { name: '/usage', get note() { return t('terminals.chat.command.usage') }, now: true, card: true },
  { name: '/diff', get note() { return t('terminals.chat.command.diff') }, now: false },
  { name: '/model', get note() { return t('terminals.chat.command.model') }, now: false },
]

// Cursor's (cursor-agent's) own: /clear starts a new chat file; /model, /usage and /resume show only in its terminal
export const CURSOR_COMMANDS: Command[] = [
  { name: '/summarize', get note() { return t('terminals.chat.command.compact') }, now: true },
  { name: '/clear', get note() { return t('terminals.chat.command.newChat') }, now: true, newChat: true },
  { name: '/commit', get note() { return t('terminals.chat.command.commit') }, now: true },
  { name: '/usage', get note() { return t('terminals.chat.command.usage') }, now: false },
  { name: '/resume', get note() { return t('terminals.chat.command.resume') }, now: false },
  { name: '/model', get note() { return t('terminals.chat.command.model') }, now: false },
]

/** /usage, for an agent whose numbers the Usage card can read (Cursor's show only in its terminal). */
export const opensUsage = (text: string, commands: Command[] = COMMANDS): boolean =>
  commands.some((c) => c.card && c.name === text.trim().split(/\s+/)[0])

/** A slash command, not a path ("/home/me/x.py fails, why?"): that is a message, as Claude takes it. */
export const isCommand = (text: string) => /^\/[^\s/]*(\s|$)/.test(text.trim())

/** A slash command HPC Hub can't show (it opens a menu in the terminal): the view switches to the terminal. */
export function needsTerminal(text: string, commands: Command[] = COMMANDS): boolean {
  const cmd = text.trim().split(/\s+/)[0]
  if (!isCommand(text)) return false
  const known = commands.find((c) => c.name === cmd)
  if (!known) return true
  return !known.now && text.trim() === cmd  // /model alone opens its menu; /model opus does not
}

/** Ctrl+F: does a tool card hold what you look for in its folded part (so it opens by itself)? */
export function toolHolds(t: { detail?: string | null; code?: string; plan?: string; result: string | null; diff?: { text: string }[] | null }, q: string): boolean {
  const low = q.trim().toLowerCase()
  if (!low) return false
  return [t.detail ?? '', t.code ?? '', t.plan ?? '', t.result ?? '', ...(t.diff ?? []).map((d) => d.text)].some((x) => x.toLowerCase().includes(low))
}

/** What Claude said it switched to, after a pick in the Model or Effort menu (or typed in the terminal), until its next
 * answer says what it used. Only this shows a pick is on: it may ask first, and you may say no. */
export function pickedNow(items: readonly Item[]): { model: string; effort: string } {
  const got = { model: '', effort: '' }
  for (let i = items.length - 1; i >= 0; i--) {
    const it = items[i]
    if (it.kind === 'text') break
    if (it.kind !== 'note') continue
    got.model ||= modelFamily(/^Set model to (.+)/.exec(it.text)?.[1])
    got.effort ||= /^Set effort level to (\w+)/.exec(it.text)?.[1] ?? ''
  }
  return got
}

/** The menu's model for a model id from Claude's file: claude-opus-5-5 -> opus, fable -> fable; '' if none fits. */
export function modelFamily(id: string | undefined): string {
  const low = (id ?? '').toLowerCase()
  return MODELS.find((m) => low.includes(m.value))?.value ?? ''
}

/** The Model menu, with the version Claude really used (claude-opus-5-6 -> Opus 5.6): "opus" is always the newest
 * one, so the version listed here is old as soon as the next comes out (2026-12-21: it said 5.5 while 5.6 ran). */
export function modelsNow(used: string | undefined): typeof MODELS {
  const id = (used ?? '').toLowerCase(), family = modelFamily(id)
  if (!family || id === family) return MODELS  // a bare "opus" is the newest one, as listed
  const after = new RegExp(`${family}-(\\d{1,2})(?:[-.](\\d{1,2}))?(?!\\d)`).exec(id)
  const v = after ?? new RegExp(`claude-(\\d{1,2})(?:[-.](\\d{1,2}))?-${family}`).exec(id)  // claude-3-5-sonnet
  const version = v ? ` ${v[1]}${v[2] ? `.${v[2]}` : ''}` : ''  // none to read: the name alone, never a wrong number
  return MODELS.map((x) => x.value !== family ? x : { value: x.value, get note() { return x.note },
    label: `${x.label.split(' ')[0]}${version}` })
}
