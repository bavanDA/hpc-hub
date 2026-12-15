// Which tabs have a Chat view, and what differs between the agents' chats (2026-11-29, the owner: the Chat view for
// ChatGPT tabs too, like Claude's).
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import { empty, merge } from './state'
import terminal from '../terminals/TerminalView.tsx?raw'
import { chatAgentOf, CHAT_AGENTS } from './agents'
import { describe as describeTool, hunks, items, needsTerminal, AGY_COMMANDS, CODEX_COMMANDS, type ChatEvent }
  from './model'
import view from './ChatView.tsx?raw'
import hook from './useChat.ts?raw'

describe('which tabs have a Chat view', () => {
  it("Claude's and ChatGPT's tabs, by their tmux names", () => {
    expect(chatAgentOf('hpchub-claude-1700001-3f2a9c1e')?.name).toBe('Claude')
    expect(chatAgentOf('hpchub-claude-123-142233')?.id).toBe('claude')  // an old one: the view says it can't follow
    expect(chatAgentOf('hpchub-codex-1700001-143000')?.name).toBe('ChatGPT')
    expect(chatAgentOf('hpchub-codex-01a2b3c4')?.id).toBe('codex')
    expect(chatAgentOf('hpchub-term-1700001-1')).toBeNull()
    expect(chatAgentOf('jdoe-work')).toBeNull()
  })

  it('each agent has its own prefix, name and / menu', () => {
    expect(new Set(CHAT_AGENTS.map((a) => a.prefix)).size).toBe(CHAT_AGENTS.length)
    for (const a of CHAT_AGENTS) {
      expect(a.prefix).toMatch(/^hpchub-[a-z]+-$/)
      expect(a.name && a.waiting && a.commands.length).toBeTruthy()
    }
  })

  it('the terminal shows Chat | Terminal for any of them, never for a plain terminal', () => {
    expect(terminal).toContain("const agent = !plain && tab.cluster !== '' ? chatAgentOf(tab.session) : null")
    expect(terminal).toContain('<ChatTitle tab={tab} name={agent.name}')
  })
})

// 2026-12-11 owner: "when I start new chat, it stucks": Claude was up, but writes its chat file only from your first
// message on, so the view said "Waiting for Claude to start..." until you wrote to it
describe('a new chat that waits for your first message', () => {
  it('says so for every agent, once its input box shows', () => {
    for (const a of CHAT_AGENTS) expect(a.ready).toBe(`${a.name} is ready. Write your first message below.`)
    expect(view).toContain('{screen?.box && agent.ready ? agent.ready : agent.waiting}</div>}')
  })
  it('and not over a question that comes first, or a message on its way', () => {
    expect(view).toContain('{state.waiting && !state.unknown && !ask && !left.length && <div')
  })
  it('knows its folder already, for a file pasted into that first message', () => {
    const s = merge(empty(), { waiting: true, cwd: '/home/jdoe/thesis' })
    expect([s.waiting, s.cwd]).toEqual([true, '/home/jdoe/thesis'])
    expect(merge(s, { waiting: true }).cwd).toBe('/home/jdoe/thesis')  // a read that could not tell keeps it
  })
})

describe("Antigravity's chat", () => {
  it('its tabs show Chat | Terminal, with its own name and / menu and no Claude switches', () => {
    const a = chatAgentOf('hpchub-agy-1700001-5e6f7a8b')
    expect([a?.id, a?.name, a?.controls]).toEqual(['agy', 'Antigravity', false])
    expect(chatAgentOf('hpchub-agy-1700001-142233')?.id).toBe('agy')  // an old tab: the view says it can't follow
    expect(a?.commands).toBe(AGY_COMMANDS)
    expect(a?.ready).toContain('Antigravity')
  })

  it('/clear follows the new chat, its menus go to the terminal', () => {
    expect(AGY_COMMANDS.find((c) => c.name === '/clear')?.newChat).toBe(true)
    expect(needsTerminal('/clear', AGY_COMMANDS)).toBe(false)
    expect(needsTerminal('/model', AGY_COMMANDS)).toBe(true)
    expect(needsTerminal('/compact', AGY_COMMANDS)).toBe(true)  // not agy's
  })

  it('is read on the node its tab runs on', () => {
    expect(hook).toMatch(/call<ReadAnswer>\('chat\.read', \{[^}]*node: tab\.node \}\)/)
  })

  it("agy's steps read as cards like Claude's", () => {
    const events: ChatEvent[] = [
      { kind: 'user', id: 'ab12cd34-0', text: 'How many rows has conf2027.csv?' },
      { kind: 'tool', id: 'call_1', name: 'Bash', input: { command: 'wc -l conf2027.csv', description: 'Count rows' } },
      { kind: 'result', id: 'ab12cd34-2-result', tool: 'call_1', text: '1200 conf2027.csv', error: false },
      { kind: 'tool', id: 'call_2', name: 'Read', input: { file_path: '/home/jdoe/survey/notes.md' } },
      { kind: 'result', id: 'ab12cd34-4-result', tool: 'call_2', text: 'user denied permission', error: true },
      { kind: 'text', id: 'ab12cd34-5', text: 'It has 1200 rows.' },
    ]
    const got = items(events, '/home/jdoe/survey')
    expect(got.map((i) => i.kind)).toEqual(['user', 'tool', 'tool', 'text'])
    const [, ran, read] = got as Extract<typeof got[number], { kind: 'tool' }>[]
    expect([ran.verb, ran.target, ran.result]).toEqual(['Ran', 'wc -l conf2027.csv', '1200 conf2027.csv'])
    expect([read.verb, read.target, read.error]).toEqual(['Read', 'notes.md', true])
  })
})

describe("ChatGPT's chat", () => {
  it("has no Claude model, effort or mode switches, and its own / menu", () => {
    expect(chatAgentOf('hpchub-codex-1-143000')?.controls).toBe(false)
    expect(chatAgentOf('hpchub-claude-1-3f2a9c1e')?.controls).toBe(true)
    expect(view).toContain("const controls = agent.id === 'codex' ? (codexMenus || codexModel) : agent.controls && <>")  // ChatGPT: its own picker
    expect(view).toContain('{agent.commands.filter((c) => !phone || c.now).map((c) => (')  // the phone: only those it can show
    expect(view).toContain('needsTerminal(msg, agent.commands)')
    expect(hook).toContain("chatAgentOf(tab.session)?.commands ?? COMMANDS")  // /new follows the new chat file
  })

  it('says its own name', () => {
    expect(view).toContain("t('terminals.chat.view.message', { who })}")
    expect(view).toContain("label={t('terminals.chat.view.copyReply', { who })}")
    expect([en.terminals.chat.view.message, en.terminals.chat.view.copyReply]).toEqual(['Message {who}', "Copy {who}'s reply"])
    expect(view).not.toMatch(/>Claude is |"Message Claude"|Copy Claude's reply/)
  })

  it('its menus that only show in the terminal go there', () => {
    expect(needsTerminal('/model', CODEX_COMMANDS)).toBe(true)
    expect(needsTerminal('/status', CODEX_COMMANDS)).toBe(true)
    expect(needsTerminal('/compact', CODEX_COMMANDS)).toBe(false)
    expect(needsTerminal('/new', CODEX_COMMANDS)).toBe(false)
    expect(needsTerminal('/effort', CODEX_COMMANDS)).toBe(true)  // Claude's: Codex has none, the terminal answers
    expect(CODEX_COMMANDS.find((c) => c.name === '/new')?.newChat).toBe(true)
  })

  it("Codex's steps read as cards like Claude's", () => {
    const events: ChatEvent[] = [
      { kind: 'user', id: 'um-1', text: 'Why did the k=80 run fail?' },
      { kind: 'tool', id: 'rs-1', name: 'Thinking', input: { text: '**Reading the log**\nThe job died at step 80.' } },
      { kind: 'result', id: 'rs-1-r', tool: 'rs-1', text: '', error: false },
      { kind: 'tool', id: 'exec-1', name: 'Bash', input: { command: 'tail -n 3 logs/run.out' } },
      { kind: 'result', id: 'exec-1-r', tool: 'exec-1', text: 'oom_kill', error: false },
      { kind: 'tool', id: 'exec-3-0', name: 'Patch', input: { file_path: '/home/jdoe/survey/run.sbatch',
        change: 'update', diff: '@@ -3,2 +3,2 @@\n #SBATCH -n 4\n-#SBATCH --mem=8G\n+#SBATCH --mem=32G\n' } },
      { kind: 'result', id: 'exec-3-0-r', tool: 'exec-3-0', text: '', error: false },
      { kind: 'tool', id: 'exec-3-1', name: 'Patch', input: { file_path: '/home/jdoe/survey/NOTES.md', change: 'add',
        content: '# Notes\nk=80 needs 32G.\n' } },
      { kind: 'text', id: 'msg-2', text: 'It ran out of memory.' },
    ]
    const got = items(events, '/home/jdoe/survey')
    expect(got.map((i) => i.kind)).toEqual(['user', 'tool', 'tool', 'tool', 'tool', 'text'])
    const [, thought, ran, edit, wrote] = got as Extract<typeof got[number], { kind: 'tool' }>[]
    expect([thought.verb, thought.target, thought.result]).toEqual(['Thought', 'Reading the log', ''])
    expect(thought.detail).toContain('The job died at step 80.')
    expect([ran.verb, ran.target, ran.result]).toEqual(['Ran', 'tail -n 3 logs/run.out', 'oom_kill'])
    expect([edit.verb, edit.target]).toEqual(['Edited', 'run.sbatch'])
    expect(edit.diff).toEqual([{ kind: 'same', text: '#SBATCH -n 4' }, { kind: 'del', text: '#SBATCH --mem=8G' },
      { kind: 'add', text: '#SBATCH --mem=32G' }])
    expect([wrote.verb, wrote.target, wrote.detail, wrote.result]).toEqual(['Wrote', 'NOTES.md', '2 lines', null])
  })

  it('a deleted or moved file says so', () => {
    expect(describeTool('Patch', { file_path: '/home/jdoe/survey/old.py', change: 'delete' }, '/home/jdoe/survey'))
      .toMatchObject({ verb: 'Deleted', target: 'old.py', diff: null })
    expect(describeTool('Patch', { file_path: 'a.py', change: 'update', move_path: 'b.py', diff: '@@\n-x\n+y' }))
      .toMatchObject({ verb: 'Edited', detail: 'moved to b.py' })
  })

  it('a diff with several hunks shows where one ends', () => {
    expect(hunks('@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n c\n\\ No newline at end of file')).toEqual([
      { kind: 'del', text: 'a' }, { kind: 'add', text: 'b' }, { kind: 'same', text: '⋯' }, { kind: 'same', text: 'c' }])
    expect(hunks('--- a comment line removed')).toEqual([{ kind: 'del', text: '-- a comment line removed' }])
  })
})
