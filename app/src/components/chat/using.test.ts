// 2026-12-01: the menus showed "Effort: As started" and no Fable; now they show what Claude's latest answer used
import { describe, expect, it } from 'vitest'

import { MODELS, modelFamily, modelsNow } from './model'
import { empty, merge } from './state'
import view from './ChatView.tsx?raw'

describe("the model and effort Claude uses", () => {
  it('offers Fable', () => expect(MODELS.map((m) => m.value)).toEqual(['fable', 'opus', 'sonnet', 'haiku']))

  it("reads the menu's model from Claude's ids", () => {
    expect(modelFamily('claude-opus-5-5')).toBe('opus')
    expect(modelFamily('fable')).toBe('fable')
    expect(modelFamily('claude-fable-5-2')).toBe('fable')
    expect(modelFamily('claude-haiku-5-5')).toBe('haiku')
    expect(modelFamily(undefined)).toBe('')
  })

  it('keeps the latest that a read said, across reads that say nothing', () => {
    let s = merge(empty(), { file: 'a', offset: 1, events: [], now: { model: 'claude-opus-5-5', effort: 'high' } })
    s = merge(s, { file: 'a', offset: 2, events: [] })
    expect(s.using).toEqual({ model: 'claude-opus-5-5', effort: 'high' })
    s = merge(s, { file: 'a', offset: 3, events: [], now: { effort: 'max' } })
    expect(s.using).toEqual({ model: 'claude-opus-5-5', effort: 'max' })
  })

  it("the menus show it, and what you pick until Claude's next answer", () => {
    expect(view).toContain('value={model || picked.model || modelFamily(used.model)}')
    expect(view).toContain('value={effort || picked.effort || used.effort}')
    expect(view).not.toContain("'As started'")
  })
})

describe('the version in the Model menu', () => {  // 2026-12-21: it said Opus 5.5 while Claude used 5.6
  it('is the one Claude used, read from its id', () => {
    const opus = (id: string) => modelsNow(id).find((m) => m.value === 'opus')?.label
    expect(opus('claude-opus-5-6')).toBe('Opus 5.6')
    expect(opus('claude-opus-6-20270301')).toBe('Opus 6')
    expect(modelsNow('claude-sonnet-7-1').find((m) => m.value === 'sonnet')?.label).toBe('Sonnet 7.1')
  })
  it('reads every form an id comes in, as the menu picks its model', () => {
    const said = (id: string) => modelsNow(id).find((m) => m.value === modelFamily(id))?.label
    expect(said('us.anthropic.claude-opus-5-5-v1:0')).toBe('Opus 5.5')
    expect(said('claude-3-5-sonnet-20241022')).toBe('Sonnet 3.5')
    expect(said('claude-opus-5.5')).toBe('Opus 5.5')
    expect(said('Claude-Opus-5-5')).toBe('Opus 5.5')
    expect(said('claude-opus-20270301')).toBe('Opus')  // no version in it: none shown
  })
  it('stays as listed for a bare name or an id it cannot read', () => {
    for (const id of ['', 'opus', 'other-model']) {
      expect(modelsNow(id).map((m) => m.label)).toEqual(MODELS.map((m) => m.label))
    }
    expect(modelsNow('claude-opus-5-6').map((m) => m.value)).toEqual(MODELS.map((m) => m.value))
  })
})
