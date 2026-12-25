import { describe, expect, it } from 'vitest'

import { takesPlaceOf, describe as describeTool, atRest, itemText, pickedNow, gaveBack, toolHolds, diff, items, needsTerminal, sameItem, shortPath, starting, type ChatEvent, type Screen } from './model'

describe('the chat as items', () => {
  const events: ChatEvent[] = [
    { kind: 'user', id: 'u1', text: 'Why did k=80 fail?' },
    { kind: 'text', id: 'a1', text: "I'll look at the log." },
    { kind: 'tool', id: 'toolu_1', name: 'Read', input: { file_path: '/home/jdoe/proj/logs/run.out' } },
    { kind: 'result', id: 'r1', tool: 'toolu_1', text: 'oom_kill', error: false },
    { kind: 'tool', id: 'toolu_2', name: 'Bash', input: { command: 'sbatch job.sh', description: 'Submit it' } },
  ]

  it('folds each result into its tool card, paths short inside the chat folder', () => {
    const got = items(events, '/home/jdoe/proj')
    expect(got.map((i) => i.kind)).toEqual(['user', 'text', 'tool', 'tool'])
    const read = got[2] as Extract<typeof got[number], { kind: 'tool' }>
    expect([read.verb, read.target, read.result]).toEqual(['Read', 'logs/run.out', 'oom_kill'])
    const ran = got[3] as Extract<typeof got[number], { kind: 'tool' }>
    expect([ran.verb, ran.target, ran.detail, ran.result]).toEqual(['Ran', 'sbatch job.sh', 'Submit it', null])
  })

  it('an edit is a before and after with a little around it', () => {
    expect(diff('a\nb\n#SBATCH --mem=32G\nc', 'a\nb\n#SBATCH --mem=50G\nc')).toEqual([
      { kind: 'same', text: 'a' }, { kind: 'same', text: 'b' },
      { kind: 'del', text: '#SBATCH --mem=32G' }, { kind: 'add', text: '#SBATCH --mem=50G' },
      { kind: 'same', text: 'c' },
    ])
  })

  it('a to-do list keeps each step and its state', () => {
    const t = describeTool('TodoWrite', { todos: [{ content: 'Find why', status: 'completed' },
      { content: 'Resubmit', status: 'in_progress' }, { content: 'Odd', status: 'weird' }] })
    expect(t.todos).toEqual([{ text: 'Find why', status: 'completed' }, { text: 'Resubmit', status: 'in_progress' },
      { text: 'Odd', status: 'pending' }])
  })

  it('paths outside the folder stay whole', () => {
    expect(shortPath('/scratch/jdoe/x', '/home/jdoe/proj')).toBe('/scratch/jdoe/x')
  })
})

describe('commands', () => {
  it('a command with a menu of its own goes to the terminal', () => {
    expect(needsTerminal('/model')).toBe(true)
    expect(needsTerminal('/model opus')).toBe(false)
    expect(needsTerminal('/compact')).toBe(false)
    expect(needsTerminal('/agents')).toBe(true)
    expect(needsTerminal('fix the plot')).toBe(false)
    expect(needsTerminal('/cost')).toBe(true)  // Claude's settings, open on Usage: nothing of it in the chat
    expect(needsTerminal('/context')).toBe(false)
    // a path is a message: the view jumped to the terminal, saying the command opens a menu there
    expect(needsTerminal('/home/me/x.py fails, why?')).toBe(false)
    expect(needsTerminal('/home/me/x.py')).toBe(false)
  })
})

describe('finding in the chat', () => {
  it('a folded tool card opens when what you look for is inside it', () => {
    const card = { detail: '', result: 'slurmstepd: error: Detected 1 oom_kill event', diff: [{ text: '#SBATCH --mem=32G' }] }
    expect(toolHolds(card, 'OOM_KILL')).toBe(true)  // any case
    expect(toolHolds(card, '--mem=32')).toBe(true)  // in the diff too
    expect(toolHolds(card, 'gpu')).toBe(false)
    expect(toolHolds(card, '  ')).toBe(false)
    expect(toolHolds({ result: null }, 'x')).toBe(false)  // still running: nothing yet
  })
})

describe('starting', () => {
  const s = (over: Partial<Screen>): Screen => ({ busy: false, mode: 'ask', ask: null, ...over })
  it('only while Claude has no input box and nothing waits on you', () => {
    expect(starting(s({ ready: false }))).toBe(true)
    expect(starting(s({ ready: true }))).toBe(false)
    expect(starting(s({ ready: false, ended: true }))).toBe(false)  // its card says so, with Continue
    expect(starting(s({}))).toBe(false)  // an older backend that doesn't say: never stuck on "starting"
    expect(starting(s({ ready: false, ask: { id: 'q', question: 'Trust this folder?', detail: '', options: [], permission: false } })))
      .toBe(false)  // the trust question comes first: answer it
    expect(starting(s({ ready: false, gone: true }))).toBe(false)
    expect(starting(null)).toBe(false)
  })
})

describe('a message Claude gave back (2026-11-22 report)', () => {
  const ev = [{ kind: 'user' as const, id: 'u1', text: 'fix the plot' }, { kind: 'text' as const, id: 'a1', text: 'Done.' },
    { kind: 'user' as const, id: 'u2', text: 'and the labels\n' }]
  it('is left out only when it is the last message and the very text in the box', () => {
    expect(items(ev, '', 'and the labels').map((i) => i.id)).toEqual(['u1', 'a1'])
    expect(items(ev, '', 'fix the plot').map((i) => i.id)).toEqual(['u1', 'a1', 'u2'])  // not the last one
    expect(items(ev, '').map((i) => i.id)).toEqual(['u1', 'a1', 'u2'])
    expect(items(ev.slice(0, 2), '', 'Done.').map((i) => i.id)).toEqual(['u1', 'a1'])  // never Claude's reply
  })
})

// 2026-11-30 report: a "۵" typed in the terminal showed as "Claude gave your message back"
describe('what sits in the box', () => {
  it('is your message given back only when it is your last message, nothing from the agent after it', () => {
    const sent: ChatEvent[] = [{ kind: 'text', id: 'a', text: 'Done.' }, { kind: 'user', id: 'u', text: 'fix the plot' }]
    expect(gaveBack(sent, 'fix the plot ')).toBe(true)
    expect(gaveBack([...sent, { kind: 'note', id: 'n', text: 'Stopped' }], 'fix the plot')).toBe(true)
    expect(gaveBack(sent, '۵')).toBe(false)  // typed in the terminal
    expect(gaveBack([...sent, { kind: 'text', id: 'b', text: 'Fixed.' }], 'fix the plot')).toBe(false)  // it answered
    expect(gaveBack(sent, '')).toBe(false)
  })
})

// The view works the items out again on every read (1.5 s); its rows are drawn again only when sameItem says no
describe('telling which items changed between two reads', () => {
  const edit: ChatEvent = { kind: 'tool', id: 't1', name: 'Edit',
    input: { file_path: '/home/jdoe/a.py', old_string: 'x = 1', new_string: 'x = 2' } }
  const todo: ChatEvent = { kind: 'tool', id: 't2', name: 'TodoWrite', input: { todos: [{ content: 'Run it', status: 'pending' }] } }
  const events: ChatEvent[] = [
    { kind: 'user', id: 'u1', text: 'Fix a.py' }, { kind: 'text', id: 'a1', text: 'On it.' }, edit, todo,
  ]

  it('nothing new: every item is the same, a tool card keeps its very diff and to-do list', () => {
    const a = items(events, '/home/jdoe'), b = items([...events], '/home/jdoe')
    expect(a.every((it, k) => sameItem(it, b[k]))).toBe(true)
    const [ea, eb] = [a[2], b[2]] as Extract<typeof a[number], { kind: 'tool' }>[]
    expect(ea).not.toBe(eb)
    expect(eb.diff).toBe(ea.diff)
    expect((b[3] as typeof ea).todos).toBe((a[3] as typeof ea).todos)
  })

  it("a tool's result coming in changes its card, and only its card", () => {
    const a = items(events, '/home/jdoe')
    const b = items([...events, { kind: 'result', id: 'r1', tool: 't1', text: 'Updated.', error: false }], '/home/jdoe')
    expect(a.map((it, k) => sameItem(it, b[k]))).toEqual([true, true, false, true])
  })

  it('another folder shortens paths differently: the card changes', () => {
    const a = items(events, '/home/jdoe'), b = items(events, '')
    expect(sameItem(a[2], b[2])).toBe(false)
    expect((b[2] as Extract<typeof b[number], { kind: 'tool' }>).target).toBe('/home/jdoe/a.py')
  })

  it('other text, another id, or a message marked sent again is a change', () => {
    const user = { kind: 'user' as const, id: 'u1', text: 'Hi' }
    expect(sameItem(user, { ...user })).toBe(true)
    expect(sameItem(user, { ...user, text: 'Hi!' })).toBe(false)
    expect(sameItem(user, { ...user, id: 'u2' })).toBe(false)
    expect(sameItem(user, { ...user, again: true })).toBe(false)
    expect(sameItem(user, { ...user, kind: 'text' })).toBe(false)
  })
})

describe('a chat whose session is over', () => {
  // 2026-12-06 report: an ended chat still said "Claude is working" with Stop, as its last look had
  const last: Screen = { busy: true, background: true, mode: 'auto', box: true, draft: 'Press up to edit queued messages',
    ask: { id: 'q', question: 'Run it?', detail: '', options: [], permission: true } }
  it('is at rest: not working, nothing to answer, nothing in its box', () => {
    expect(atRest(last, true)).toEqual({ busy: false, background: false, mode: 'auto', box: true, draft: '', ask: null })
  })
  it('a running one is shown as it is', () => {
    expect(atRest(last, false)).toBe(last)
    expect(atRest(null, true)).toBeNull()
  })
})

describe('what a card says of a tool call', () => {
  const card = (name: string, input: Record<string, unknown>) =>
    items([{ kind: 'tool', id: 't', name, input }])[0] as Extract<ReturnType<typeof items>[number], { kind: 'tool' }>
  it('a command of several lines is there whole, not only its first line', () => {
    const command = 'cat > job.sh <<E\n#SBATCH --mem=50G\nE\nrm -r old_results'
    const got = card('Bash', { command, description: 'Write the job' })
    expect(got).toMatchObject({ target: 'cat > job.sh <<E', code: command, detail: 'Write the job' })
    expect(toolHolds(got, 'old_results')).toBe(true)
  })
  it('so is a long one, which its row cuts; a short one says it all there', () => {
    const command = `ls ${'/a/long/path'.repeat(20)}`
    expect(card('Bash', { command }).code).toBe(command)
    expect(card('Bash', { command: 'squeue --me' }).code).toBeUndefined()
  })
  it('a plan is its own text, whole', () => {
    const plan = `# Resize the job\n\n${'- a step\n'.repeat(200)}- the last step`
    const got = card('ExitPlanMode', { plan, planFilePath: '/home/jdoe/.claude/plans/x.md' })
    expect(got).toMatchObject({ verb: 'Planned', target: 'Resize the job', plan, detail: '' })
    expect(toolHolds(got, 'last step')).toBe(true)
    expect(itemText(got)).toContain('the last step')
  })
  it('any other tool says what it was given, all of it', () => {
    const got = card('mcp__hub__move', { from: 'a'.repeat(400), to: { x: 1 } })
    expect(got.verb).toBe('move')
    expect(got.detail).toBe(`from: ${'a'.repeat(400)}\nto: {"x":1}`)
    expect(card('ExitPlanMode', {}).detail).toBe('')
  })
})

describe('the model Claude says it switched to', () => {
  const note = (text: string): ChatEvent => ({ kind: 'note', id: text, text })
  const answer: ChatEvent = { kind: 'text', id: 'a', text: 'Set model to `Opus 5.6`' }  // its words, not a switch
  it('counts until its next answer', () => {
    const said = [answer, note('Set model to `Haiku 5.5` and saved as your default for new sessions'),
      note('Set effort level to low (saved as your default for new sessions): Quick')]
    expect(pickedNow(items(said))).toEqual({ model: 'haiku', effort: 'low' })
    expect(pickedNow(items([...said, note('Set model to `Sonnet 5.6`')])).model).toBe('sonnet')
    expect(pickedNow(items([...said, { ...answer, id: 'b' }]))).toEqual({ model: '', effort: '' })
  })
})

describe('a text that sits unsent in the box of the agent', () => {
  it('is replaced only when Chat gave it to you to edit, and none of your words go lost', () => {
    expect(takesPlaceOf('fix the plot', 'fix the plot', 'fix the second plot', true)).toBe('fix the plot')  // given back
    expect(takesPlaceOf('fix the plot', 'fix the plot', 'fix the plot, please', false)).toBe('fix the plot')
    expect(takesPlaceOf('fix the plot', '', 'fix  the plot', false)).toBe('fix the plot')
    expect(takesPlaceOf('my own notes', 'my own notes', 'something else', false)).toBe('')
    expect(takesPlaceOf('my own notes', '', 'my own notes and more', false)).toBe('')  // it never was in your box
    expect(takesPlaceOf('', '', 'hello', true)).toBe('')
  })
})
