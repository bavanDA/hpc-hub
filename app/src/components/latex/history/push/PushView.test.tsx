import { Children, isValidElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { Spot, SyncState } from '../../../../types/history'
import { PushView } from './PushView'

const spot: Spot = { path: 's2.tex', index: 0, line: 1, end: 1, mine: ['a line of mine'], theirs: [], base: [], before: [],
  after: [], mine_commit: null, theirs_commit: null,
  whole: { mine: { is: 'text', size: 15 }, theirs: { is: 'deleted', size: 0 } } }
const paused = (r: Partial<SyncState>): SyncState => ({ push: false, stage: 'back', branch: 'main', upstream: 'origin/main',
  remote: 'origin', pulled: 1, pulled_by: 'asmith', pulled_at: 0, changes: 1, pushed: 0, spots: [], ...r })
type Props = { onClick?: () => void; children?: ReactNode }
const nothing = () => {}
const show = (p: Partial<Parameters<typeof PushView>[0]>) => renderToStaticMarkup(<PushView push={false} steps={[]}
  running={false} paused={null} error="" busy={false} onWhere={nothing} onStop={nothing} onContinue={nothing}
  onRetry={nothing} onOpen={nothing} {...p} />)
const continueOff = (html: string) => /<button[^>]*disabled=""[^>]*>Continue<\/button>/.test(html)

describe('a paused push or update', () => {
  it('asks about a file one side deleted, as a whole', () => {
    const html = show({ paused: paused({ spots: [spot] }) })
    expect(html).toContain('asmith deleted this file.')
    expect(html).toContain('a line of mine')
    expect(html).toContain('Keep mine')
    expect(html).not.toContain('Keep both')
    expect(html).not.toContain('Your commit is pushed')
    expect(continueOff(html)).toBe(true)
  })
  it('can go on when it was cut off with nothing to settle', () => {
    const html = show({ paused: paused({ stage: 'pull', cut: true }) })
    expect(html).toContain('This did not finish.')
    expect(continueOff(html)).toBe(false)
  })
  it('says that your commit is pushed only when one was', () => {
    const back = { push: true, spots: [spot] }
    expect(show({ push: true, paused: paused({ ...back, pushed: 1 }) })).toContain('Your commit is pushed')
    expect(show({ push: true, paused: paused(back) })).toContain('This is about your changes not committed yet.')
  })
  it('says why nothing was pushed while it brings your changes back', () => {
    const html = show({ push: true, paused: paused({ push: true, spots: [spot], push_error: 'Nothing was pushed: no.' }) })
    expect(html).toContain('Nothing was pushed: no.')
    expect(html).not.toContain('Your commit is pushed')
  })
})

describe('a push from a branch that follows one with another name', () => {
  it('asks where it goes, with no Retry', () => {
    const html = show({ push: true, error: 'Where should your commits go?', where: { branch: 'work', target: 'main' } })
    expect(html).toContain('Push to work')
    expect(html).toContain('Push to main')
    expect(html).not.toContain('Try again')
  })
  it('goes where the button you press says', () => {
    const went: string[] = []
    const press = (label: string) => {
      const find = (n: ReactNode): (() => void) | undefined => Children.toArray(n).filter(isValidElement<Props>)
        .map((el) => el.props.onClick && [el.props.children].flat().join('') === label ? el.props.onClick
          : find(el.props.children)).find(Boolean)
      const Spy = () => {
        find(PushView({ push: true, steps: [], running: false, paused: null, error: 'Where?', busy: false, onStop: nothing,
          where: { branch: 'work', target: 'main' }, onWhere: (to) => went.push(to), onContinue: nothing, onRetry: nothing,
          onOpen: nothing }))?.()
        return null
      }
      renderToStaticMarkup(<Spy />)
    }
    press('Push to work')
    press('Push to main')
    expect(went).toEqual(['own', 'upstream'])
  })
})
