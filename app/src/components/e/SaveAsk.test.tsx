// Closing a cluster's settings (or leaving Agent permissions) with changes not saved asks Save, Don't save or Cancel,
// never "Throw away" (2026-12-16, the owner). Save goes on only once it saved; a failed save stays where you were.
import { isValidElement, type ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import phonePermissions from '../../../../mobile/src/parts/agents/Permissions.tsx?raw'
import phoneSettings from '../../../../mobile/src/parts/clusters/SettingsWindow.tsx?raw'
import permissions from '../../pages/Permissions.tsx?raw'
import settings from '../clusters/SettingsDialog.tsx?raw'
import { ConfirmDialog } from './ConfirmDialog'
import { SaveAsk } from './SaveAsk'
import { saveThen } from './saveThen'

vi.mock('../ui/OnTop', () => ({ OnTop: ({ children }: { children: unknown }) => children }))

type El = ReactElement<Record<string, unknown>>
const did: string[] = []
const props = { onSave: () => did.push('save'), onDiscard: () => did.push('discard'), onClose: () => did.push('close') }
// SaveAsk draws ConfirmDialog, which draws EDialog with its three buttons along the bottom
const dialog = () => ConfirmDialog((SaveAsk(props) as El).props as Parameters<typeof ConfirmDialog>[0]) as El
const buttons = () => ((dialog().props.actions as El).props.children as (El | false)[]).filter(isValidElement) as El[]
const press = (i: number) => (buttons()[i].props.onClick as () => void)()

beforeEach(() => { did.length = 0 })

describe('the question', () => {
  it('asks to save, with Cancel, Don\'t save and Save, Save the main one', () => {
    expect(dialog().props.title).toBe('Save your changes?')
    expect(buttons().map((b) => b.props.children)).toEqual(['Cancel', "Don't save", 'Save'])
    expect(buttons()[2].props.kind).toBe('primary')
  })

  it('Cancel and the window\'s X only close the question; Don\'t save and Save each do their own thing', () => {
    press(0)
    expect(did).toEqual(['close'])
    did.length = 0
    ;(dialog().props.onClose as () => void)()
    expect(did).toEqual(['close'])
    did.length = 0
    press(1)
    expect(did).toEqual(['close', 'discard'])
    did.length = 0
    press(2)
    expect(did).toEqual(['close', 'save'])
  })
})

describe('Save', () => {
  it('goes on once it saved', async () => {
    const go = vi.fn()
    await saveThen(async () => true, go)
    expect(go).toHaveBeenCalledOnce()
  })

  it('stays when saving failed (the window says why)', async () => {
    const go = vi.fn()
    await saveThen(async () => false, go)
    expect(go).not.toHaveBeenCalled()
  })
})

describe('where it is asked', () => {
  it.each([['the settings window', settings], ['the phone\'s settings window', phoneSettings]])(
    '%s: Save saves and closes only once saved, Don\'t save closes, Cancel stays', (_, src) => {
      expect(src).toMatch(/<SaveAsk[^>]*onSave=\{\(\) => void saveThen\(save, onClose\)\} onDiscard=\{onClose\}\s+onClose=\{\(\) => setOpen\(null\)\} \/>/)
      // a failed save answers false and leaves the window open with the error
      const save = src.slice(src.indexOf('async function save'), src.indexOf('async function forget'))
      expect(save).toContain('setError((e as Error).message)')
      expect(save).toContain('return false')
      expect(save).not.toContain('onClose()')
      expect(src).toContain('onClick={() => void saveThen(save, onClose)}')  // its own Save button, the same way
    })

  it.each([['Agent permissions', permissions], ['the phone\'s Agent permissions', phonePermissions]])(
    '%s: Save goes on only once saved, Don\'t save goes on, Cancel stays', (_, src) => {
      expect(src).toContain('onClose={() => setLeaving(null)} onDiscard={proceed(leaving)}')
      expect(src).toContain('onSave={() => void saveThen(() => (numbersOk ? save() : Promise.resolve(false)), proceed(leaving))}')
      expect(src).toContain(".catch((e: Error) => { toast(")
      expect(src).toContain('return false })')
    })

  it('none asks to throw changes away any more', () => {
    for (const src of [settings, phoneSettings, permissions, phonePermissions]) expect(src).not.toMatch(/throwAway|throwAsk/)
  })
})
