import { describe, expect, it } from 'vitest'
import { en } from '../../i18n'
import { codexSlug, effortChoices, effortLine, effortValue, modelChoices, modelLine, type CodexModel } from './codexModels'
import view from './ChatView.tsx?raw'

const LIST: CodexModel[] = [
  { slug: 'gpt-x', name: 'GPT-X', note: 'Most capable.', default: 'low',
    efforts: [{ value: 'low', note: 'Lighter' }, { value: 'xhigh', note: 'Extra' }] },
  { slug: 'gpt-y', name: 'GPT-Y', note: 'Fast.', default: 'medium', efforts: [{ value: 'medium', note: 'Balanced' }] },
]

describe("ChatGPT's Model and Effort menus, like Claude's", () => {
  it('reads the footer into the menus', () => {
    expect(codexSlug(LIST, 'GPT-X')).toBe('gpt-x')
    expect(codexSlug(LIST, 'gpt-y')).toBe('gpt-y')
    expect(codexSlug(LIST, 'GPT-Z')).toBe('')
    // a newer footer writes a space where the list has a dash
    expect(codexSlug([{ ...LIST[0], slug: 'gpt-6.3-astra', name: 'GPT-6.3-Astra' }], 'GPT-6.3 Astra')).toBe('gpt-6.3-astra')
    expect(effortValue('extra high')).toBe('xhigh')
    expect(effortValue('High')).toBe('high')
  })

  it("lists Codex's own models and each one's levels", () => {
    expect(modelChoices(LIST).map((c) => c.label)).toEqual(['GPT-X', 'GPT-Y'])
    // the one in use, when Codex's list doesn't have it: its name, not only "Model"
    expect(modelChoices(LIST, 'gpt-z').map((c) => c.label)).toEqual(['gpt-z', 'GPT-X', 'GPT-Y'])
    expect(modelChoices(LIST, 'gpt-y')).toHaveLength(2)
    expect(effortChoices(LIST[0])).toEqual([{ value: 'low', label: 'Low', note: 'Lighter' },
      { value: 'xhigh', label: 'Extra high', note: 'Extra' }])
  })

  it('names every level ChatGPT has', () => {
    const levels = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent']
    const m = { ...LIST[0], efforts: levels.map((value) => ({ value, note: '' })) }
    expect(effortChoices(m).map((c) => c.label)).toEqual(['Low', 'Medium', 'High', 'Extra high', 'Max', 'Ultra', 'Persistent'])
  })

  it('changes both with one /model line, keeping the level when the new model has it', () => {
    expect(modelLine(LIST[0], 'xhigh')).toBe('/model gpt-x --reasoning=xhigh')
    expect(modelLine(LIST[1], 'xhigh')).toBe('/model gpt-y --reasoning=medium')
    expect(effortLine('low')).toBe('/model --reasoning=low')
  })

  it('shows them where Claude shows its own, and says to wait while ChatGPT works', () => {
    expect(view).toContain("<Menu label={t('terminals.chat.view.model')} value={codexNow} choices={modelChoices(codexList, codexNow)}")
    expect(view).toContain("call<CodexModel[]>('chat.codex_models', { cluster: tab.cluster })")
    expect(view).toContain("t('terminals.chat.view.codexWorking')")
    expect(en.terminals.chat.view.codexWorking).toBe('ChatGPT is working. Change the model when it is done')
  })
})
