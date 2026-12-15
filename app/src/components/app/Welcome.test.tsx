// 2026-12-15, the owner: someone from another university was stuck on the welcome. Only the built-in clusters are
// listed and Continue stays off until you pick one. "My cluster isn't here" ends it on Add a server, and the Skip
// ("Continue without clusters": the word Skip is out, docs/design/feedback-rules.md) ends it
// with no cluster.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import app from '../../App.tsx?raw'
import { en } from '../../i18n'
import { setupSteps } from './onboarding/step'
import { addServerAsked, withoutAddServer, type SetupStatus } from './setup'
import { endWelcome, Welcome, WelcomeView } from './Welcome'

const calls = vi.hoisted(() => {
  (globalThis as { window?: unknown }).window ??= globalThis  // platform.ts looks at window
  return [] as [string, unknown][]
})
vi.mock('../../rpc', () => ({
  call: (method: string, params?: unknown) => {
    calls.push([method, params])
    const ids = (params as { ids?: string[] } | undefined)?.ids ?? []
    return Promise.resolve({ first_run: false, chosen: ids, choices: [] })
  },
}))

const W = en.app.welcome
const status: SetupStatus = { first_run: true, chosen: ['alpha', 'beta'], choices: [
  { id: 'alpha', name: 'Alpha (Example U)', short: 'Alpha', org: 'Example U', host: 'alpha.example.edu', vpn: false,
    second_factor: '' },
  { id: 'beta', name: 'Beta', host: 'beta.example.edu', vpn: false, second_factor: '' },
] }
const HOME = 'http://tauri.localhost/'
const where = globalThis as unknown as { location: URL; history: Pick<History, 'state' | 'replaceState'> }

beforeEach(() => {
  calls.length = 0
  where.location = new URL(HOME)
  where.history = { state: null, replaceState: (_s, _t, url) => { where.location = new URL(String(url)) } }
})

const html = () => renderToStaticMarkup(<Welcome status={status} onDone={() => {}} />).replaceAll('&#x27;', "'")

type Props = { onClick?: () => void; disabled?: boolean; children?: ReactNode }
/** The buttons of the screen, as drawn with these picks: their words and what a click does. */
function buttons(picked: string[], on: Partial<Record<'onToggle' | 'onContinue' | 'onSkip' | 'onOther', () => void>>) {
  const found: { words: string; props: Props }[] = []
  const words = (n: ReactNode): string => Array.isArray(n) ? n.map(words).join('')
    : isValidElement(n) ? words((n.props as Props).children) : typeof n === 'string' ? n : ''
  const walk = (n: ReactNode) => {
    if (Array.isArray(n)) return n.forEach(walk)
    if (!isValidElement(n)) return
    const el = n as ReactElement<Props>
    if (el.type === 'button' || typeof el.type === 'function' && el.type.name === 'Button') {
      found.push({ words: words(el.props.children), props: el.props })
    }
    walk(el.props.children)
  }
  walk(WelcomeView({ status, picked, error: '', onToggle: () => {}, onContinue: () => {}, onSkip: () => {},
    onOther: () => {}, ...on }))
  return found
}

describe('the welcome when your cluster is not listed', () => {
  it('shows a "My cluster isn\'t here" card after the clusters', () => {
    const out = html()
    expect(W.notListed).toBe("My cluster isn't here")
    expect(out).toMatch(new RegExp(`<button[^>]*>(?:(?!</button>).)*${W.notListed}(?:(?!</button>).)*` +
      `${en.clusters.addServer.open}(?:(?!</button>).)*</button>`))
    expect(out.indexOf('Beta')).toBeLessThan(out.indexOf(W.notListed))
  })

  it('the card opens Add a server once the welcome is done', async () => {
    const onOther = vi.fn()
    buttons([], { onOther }).find((b) => b.words.includes(W.notListed))!.props.onClick!()
    expect(onOther).toHaveBeenCalledOnce()
    expect(await endWelcome(status, [], true)).toEqual([])  // nothing picked: no cluster, and no sign-in step
    expect(calls).toEqual([['setup.skip', {}]])
    expect(addServerAsked(where.location.search)).toBe(true)
    expect(withoutAddServer(where.location.href)).toBe(HOME)
    // the window reloads after the welcome (and the sign-in steps): the app opens on Clusters with Add a server
    expect(app).toContain('if (addServerAsked(location.search)) {')
    expect(app).toMatch(/if \(addServerAsked\(location\.search\)\) \{\s+openDraft\(\)\s+history\.replaceState\(history\.state, '', withoutAddServer\(location\.href\)\)/)
  })

  it('with clusters picked too, the card keeps them and still opens Add a server', async () => {
    expect(await endWelcome(status, ['beta'], true)).toEqual(['beta'])
    expect(calls).toEqual([['setup.choose', { ids: ['beta'] }]])
    expect(addServerAsked(where.location.search)).toBe(true)
  })

  it('Skip (Continue without clusters) finishes the welcome with no cluster', async () => {
    const onSkip = vi.fn()
    const skip = buttons([], { onSkip }).find((b) => b.words === W.without)!
    expect(skip.props.disabled).toBeFalsy()
    skip.props.onClick!()
    expect(onSkip).toHaveBeenCalledOnce()
    expect(await endWelcome(status, [], false)).toEqual([])
    expect(calls).toEqual([['setup.skip', {}]])
    expect(where.location.href).toBe(HOME)  // the app opens as usual, no window over it
    expect(setupSteps([], [])).toEqual([])  // no sign-in step: Onboarding goes straight to the app
    expect(app).toContain(': looked ? <Welcome status={setup} onDone={setOnboard} />')
  })

  it('Continue stays off with nothing picked, on once a cluster is', () => {
    const cont = (picked: string[]) => buttons(picked, {}).find((b) => b.words === en.common.continue)!.props
    expect(cont([]).disabled).toBe(true)
    expect(cont(['alpha']).disabled).toBe(false)
    expect(html()).toMatch(new RegExp(`<button[^>]*disabled=""[^>]*>${en.common.continue}</button>`))
  })
})
