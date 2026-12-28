// Stop on a session whose job had ended already: the backend's note is shown, on the desktop and on the phone page.
import { describe, expect, it } from 'vitest'

import phoneAgents from '../../../../mobile/src/parts/agents/Running.tsx?raw'
import phoneActions from '../../../../mobile/src/parts/terminal/SessionActions.tsx?raw'
import phoneMenu from '../../../../mobile/src/parts/terminal/sessionMenu.tsx?raw'
import panel from '../code/desktop/TerminalPanel.tsx?raw'
import menu from './SessionMenu.tsx?raw'
import { sayStopped } from './stopped'

const NOTE = 'The job on n0042 has ended, and this session with it'

describe('what Stop answers', () => {
  it.each([[{ note: NOTE }, [NOTE]], [{ note: '' }, []], [null, []]])('%j', (got, said) => {
    const shown: string[] = []
    sayStopped((text) => shown.push(text), got)
    expect(shown).toEqual(said)
  })
  // a run() of a menu takes what to do after; the panel's call has its own then
  it.each([['the session menu', menu], ['the phone page of agents', phoneAgents], ['the phone menu', phoneMenu],
    ['the phone actions', phoneActions]])('is shown by %s', (_, source) => {
    expect(source.match(/'terminals\.stop'/g)).toHaveLength(1)
    expect(source).toMatch(/run\('terminals\.stop', \{[^}]*\}, \(got\) => sayStopped\(toast, got\)\)/)
    expect(source).toMatch(/\.then\(after\)/)
  })
  it('is shown by the terminal panel', () => {
    expect(panel).toMatch(/call\('terminals\.stop', \{[^}]*\}\)\s*\.then\(\(got\) => sayStopped\(toast, got\)\)/)
  })
})
