import { afterEach, describe, expect, it } from 'vitest'

import { en, setLanguage } from '../../i18n'
import type { Transfer } from '../../types/files'
import { copiedName, finishedMessage, startedMessage } from './messages'

const transfer = (error = '', cancelled = false): Transfer => ({ id: '1', title: 'data.csv: alpha to beta',
  how: 'laptop', done: 1, total: 1, status: '', finished: true, error, cancelled })

describe('finishedMessage', () => {
  it('names the copied file before the colon', () => expect(finishedMessage(transfer())).toBe('Copied data.csv'))
  it('says a cancel plainly', () => expect(finishedMessage(transfer('Cancelled', true))).toBe('Copy cancelled'))
  it('knows a cancel by its flag, not its words (they come in the app\'s language)', () =>
    expect(finishedMessage(transfer('Abgebrochen', true))).toBe('Copy cancelled'))
  it('says what a stopped copy had done already', () => {
    const note = 'Cancelled. Already done before that: 3 replaced, 1 added'
    expect(finishedMessage({ ...transfer(note, true), note })).toBe(note)
  })
  it('passes other errors on', () => expect(finishedMessage(transfer('disk full'))).toBe('Copy failed: disk full'))
})

describe('the copied name', () => {
  afterEach(() => setLanguage('en', en))
  it('comes from the backend, not from a title in its language', () => {
    setLanguage('xx', { code: { files: { copy: { done: '{name} kopiert' } } } })
    expect(finishedMessage({ ...transfer(), title: 'Ergebnisse: Wulver → Yale:~', name: 'results' }))
      .toBe('results kopiert')
    expect(copiedName({ title: 'data.csv: alpha to beta' })).toBe('data.csv')  // an older backend: no name
  })
})

describe('startedMessage', () => {
  it('names the file on the same cluster', () => expect(startedMessage(true, 'laptop', 'a.py')).toBe('Copying a.py…'))
  it('points to progress between clusters', () => {
    expect(startedMessage(false, 'globus', 'a.py')).toBe('Sent to Globus. Progress is below')
    expect(startedMessage(false, 'laptop', 'a.py')).toBe('Copying. Progress is below')
  })
})
