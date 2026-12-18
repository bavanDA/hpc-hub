// What "Bring back" in the Get a node window lists (the owner's answers of 2026-12-02): every session that died with
// the last node, ticked; one that finished by itself is not listed; agents get "continue" unless you change it; and the
// size of the job that ended, offered as "Use that size".
import { describe, expect, it } from 'vitest'

import type { Profile } from '../../../types/clusters'
import { chosen, endedSize, lastNode, sizeDiffers, startDraft, updateDraft } from './picks'
import type { KeptTab, Workspace } from './types'

const tab = (session: string, state: KeptTab['state'], fields: Partial<KeptTab> = {}): KeptTab =>
  ({ session, kind: 'tmux', title: session, color: '', node: 'n0042', job: '812345', folder: '/home/jdoe/survey',
    state, ended: 1000, ...fields })

const CLAUDE = 'hpchub-claude-812345-3f2a9c1e'
const CODEX = 'hpchub-codex-812345-ab12cd34'
const SHELL = 'hpchub-term-1202-101500'
const PREP = 'hpchub-term-1202-093000'
const LATEX = 'hpchub-term-1202-120000'

const space: Workspace = {
  tabs: [tab(CLAUDE, 'gone'), tab(CODEX, 'gone'), tab(SHELL, 'gone'), tab(PREP, 'ended'), tab(LATEX, 'live')],
  jobs: { 812345: { state: 'TIMEOUT', end: 1764700920, cpus: 8, mem_gb: 32, time: '04:00:00', partition: 'general',
    node: 'n0042' } },
  offered: [CLAUDE, CODEX, SHELL], last: '812345', by: 'ab12', updated: 0,
}

const saved: Profile = { cpus: 2, mem_gb: 8, time: '04:00:00', partition: 'general', account: 'ab12', qos: 'standard',
  gpus: 0, gpu_type: '' }

describe('Bring back\'s list', () => {
  it('has each session that died with the last node, ticked', () => {
    const d = startDraft(space)
    expect(d.ids).toEqual([CLAUDE, CODEX, SHELL])
    expect(Object.values(d.picks).every(Boolean)).toBe(true)
  })
  it('leaves out a session that finished by itself, and a live one', () => {
    const d = startDraft({ ...space, offered: [...space.offered, PREP, LATEX] })
    expect(d.ids).not.toContain(PREP)
    expect(d.ids).not.toContain(LATEX)
  })
  it('lists the tab whose Continue or Open again opened it, too', () => {
    expect(startDraft(space, PREP).ids).toEqual([CLAUDE, CODEX, SHELL, PREP])
  })
  it('starts each agent without an automatic message, and a shell with nothing', () => {
    const d = startDraft(space)
    expect(d.messages).toEqual({ [CLAUDE]: '', [CODEX]: '' })
    expect(chosen(d)).toEqual([{ session: CLAUDE, message: '' }, { session: CODEX, message: '' },
      { session: SHELL, message: '' }])
  })
  it('brings back only what stays ticked, with the message you wrote', () => {
    const d = startDraft(space)
    const mine = { ...d, picks: { ...d.picks, [CODEX]: false }, messages: { ...d.messages, [CLAUDE]: 'go on' } }
    expect(chosen(mine)).toEqual([{ session: CLAUDE, message: 'go on' }, { session: SHELL, message: '' }])
  })
  it('keeps your ticks while the window is open, but a new window starts all ticked again', () => {
    const d = startDraft(space)
    const mine = { ...d, picks: { ...d.picks, [SHELL]: false } }
    expect(updateDraft(mine, space).picks[SHELL]).toBe(false)
    expect(startDraft(space).picks[SHELL]).toBe(true)
  })
  it('says which node and job they ran on', () => {
    expect(lastNode(space)).toEqual({ node: 'n0042', job: '812345', end: 1764700920, state: 'TIMEOUT' })
  })
})

describe('the size of the job that ended', () => {
  it('fills cores, memory, time and queue, and keeps your account and priority', () => {
    expect(endedSize(space.jobs['812345'], saved)).toEqual({ ...saved, cpus: 8, mem_gb: 32, time: '04:00:00',
      account: 'ab12', qos: 'standard' })
  })
  it('keeps a GPU and its kind', () => {
    const p = endedSize({ cpus: 4, mem_gb: 16, time: '1-00:00:00', partition: 'gpu', gpus: 2, gpu_type: 'a100' }, saved)
    expect(p).toMatchObject({ cpus: 4, gpus: 2, gpu_type: 'a100', partition: 'gpu', time: '1-00:00:00' })
  })
  it('is offered ("Use that size") only when the window asks for another one', () => {
    const job = space.jobs['812345']
    expect(sizeDiffers(saved, job)).toBe(true)
    expect(sizeDiffers(endedSize(job, saved), job)).toBe(false)
    expect(sizeDiffers({ ...endedSize(job, saved), time: '02:00:00' }, job)).toBe(true)
    expect(sizeDiffers(saved, {})).toBe(false)  // sacct didn't say
  })
})
