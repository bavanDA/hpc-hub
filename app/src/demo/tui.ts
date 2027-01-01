// What an agent's tab shows in its Terminal view: the same chat as its Chat view (chat.ts), drawn as the agents draw it.
import type { ChatEvent } from '../components/chat/model'

const c = (code: string, text: string) => `\x1b[${code}m${text}\x1b[0m`
// eslint-disable-next-line no-control-regex
const CODES = /\x1b\[[0-9;]*m/g
const size = (s: string) => s.replace(CODES, '').length
const marked = (s: string) => s.replace(/\*\*([^*]+)\*\*/g, (_, x: string) => c('1', x)).replace(/`([^`]+)`/g, (_, x: string) => c('36', x))
  .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')

/** Words broken at the width; the next rows begin with as many spaces as `pad`. */
function wrap(text: string, width: number, pad = 0): string[] {
  const rows: string[] = []
  let row = ''
  for (const word of text.split(' ')) {
    if (row.trim() && size(row) + 1 + size(word) > width) { rows.push(row); row = ' '.repeat(pad) + word } else row = row ? `${row} ${word}` : word
  }
  return [...rows, row]
}

function table(lines: string[], width: number): string[] {
  const cells = lines.filter((l) => !/^\|[\s:|-]+\|$/.test(l)).map((l) => l.slice(1, -1).split('|').map((x) => marked(x.trim())))
  const n = cells[0].length, room = width - 3 * n - 1
  const want = Array.from({ length: n }, (_, i) => Math.max(...cells.map((r) => size(r[i] ?? ''))))
  const total = want.reduce((a, b) => a + b, 0)
  const wide = total <= room ? want : want.map((w) => Math.max(8, Math.floor((w / total) * room)))
  const rule = (a: string, b: string, z: string) => a + wide.map((w) => '─'.repeat(w + 2)).join(b) + z
  const out = [rule('┌', '┬', '┐')]
  cells.forEach((r, k) => {
    const parts = wide.map((w, i) => wrap(r[i] ?? '', w))
    for (let j = 0; j < Math.max(...parts.map((p) => p.length)); j++) {
      out.push(`│${wide.map((w, i) => ` ${parts[i][j] ?? ''}${' '.repeat(Math.max(0, w - size(parts[i][j] ?? '')))} `).join('│')}│`)
    }
    out.push(k === cells.length - 1 ? rule('└', '┴', '┘') : rule('├', '┼', '┤'))
  })
  return out
}

function prose(text: string, width: number): string[] {
  const out: string[] = []
  const lines = text.split('\n')
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].startsWith('|')) {
      let j = i
      while (lines[j]?.startsWith('|')) j++
      out.push(...table(lines.slice(i, j), width))
      i = j - 1
    } else if (/^```/.test(lines[i])) continue
    else if (/^#+ /.test(lines[i])) out.push(c('1', lines[i].replace(/^#+ /, '')))
    else out.push(...wrap(marked(lines[i]), width, /^(\d+\.|[-*]) /.exec(lines[i])?.[0].length ?? 0))
  }
  return out
}

type Look = { prompt: string; dot: string; title: string }
const LOOKS: Record<string, Look> = {
  claude: { prompt: '❯', dot: c('38;5;173', '●'), title: 'Claude Code' },
  codex: { prompt: '›', dot: c('32', '•'), title: 'OpenAI Codex' },
  agy: { prompt: '>', dot: c('34', '●'), title: 'Antigravity CLI' },
}

/** The rows of the whole chat, oldest first. */
export function rowsOf(agent: string, events: ChatEvent[], cwd: string, cols: number): string[] {
  const look = LOOKS[agent] ?? LOOKS.claude
  const width = Math.max(30, cols - 4)
  const rows = [`${c('1', look.title)}  ${c('2', cwd)}`]
  let pictures = 0
  for (const e of events) {
    if (e.kind === 'user') {
      const text = e.text.replace(/\S*\/\.hpc-hub\/pastes\/\S+/g, () => `[Image #${++pictures}]`)
      const said = text.split('\n').flatMap((l) => wrap(l, width))
      rows.push('', ...said.map((l, i) => `${i ? ' ' : c('1', look.prompt)} ${c('1', l)}`))
    } else if (e.kind === 'text') {
      rows.push('', ...prose(e.text, width).map((l, i) => `${i ? ' ' : look.dot} ${l}`))
    } else if (e.kind === 'tool') {
      const todos = e.input.todos as { content: string; status: string }[] | undefined
      if (todos) {
        rows.push('', `${look.dot} ${c('1', 'Update todos')}`, ...todos.map((x) => `  ${x.status === 'completed' ? c('2', `☒ ${x.content}`)
          : x.status === 'in_progress' ? c('1', `☐ ${x.content}`) : `☐ ${x.content}`}`))
        continue
      }
      const what = String(e.input.command ?? e.input.file_path ?? e.input.url ?? '').split('\n')[0]
      rows.push('', ...wrap(`${look.dot} ${c('1', e.name)}(${what})`, width, 4))
    } else if (e.kind === 'result') {
      const lines = e.text.split('\n').filter((l) => l.trim()).flatMap((l) => wrap(l, width - 4))
      rows.push(...lines.slice(0, 5).map((l, i) => c(e.error ? '31' : '2', `  ${i ? ' ' : '⎿'}  ${l}`)))
      if (lines.length > 5) rows.push(c('2', `     … ${lines.length - 5} more lines`))
    }
  }
  return rows
}

/** What stands under the chat: the question waiting for an answer, or the box you type in (at: where the cursor goes, from the last row up). */
export function footOf(agent: string, cols: number, foot: string, ask: { question: string; detail: string; options: { key: string; label: string }[] } | null,
  typed: string): { rows: string[]; up: number; right: number } {
  const look = LOOKS[agent] ?? LOOKS.claude, rule = c('2', '─'.repeat(Math.max(10, cols - 1)))
  if (ask) {
    return { rows: ['', rule, ...ask.detail.split('\n').map((l, i) => (i ? l : c('1', l))), '', ask.question,
      ...ask.options.map((o, i) => (i ? `  ${o.key}. ${o.label}` : c('36', `❯ ${o.key}. ${o.label}`)))], up: 0, right: 0 }
  }
  return { rows: ['', rule, `${look.prompt} ${typed}`, rule, c('2', `  ${foot}`)], up: 2, right: 2 + typed.length }
}
