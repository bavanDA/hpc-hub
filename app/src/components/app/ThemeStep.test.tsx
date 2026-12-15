// 2026-12-06, the owner: the first start should ask which theme first, before which clusters you use.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import app from '../../App.tsx?raw'
import { ThemeStep } from './ThemeStep'

vi.hoisted(() => { (globalThis as { window?: unknown }).window ??= globalThis })  // platform.ts looks at window
vi.mock('../../rpc', () => ({ call: () => Promise.resolve({}) }))
vi.mock('../../theme', () => ({
  getAppearance: () => 'dark',
  setAppearance: () => {},
  THEMES: [
    { id: 'system', base: '', sample: ['#ffffff', '#f4f4f4', '#e6e6e6', '#0a0a0a', '#0a0a0a'] },
    { id: 'light', base: 'light', sample: ['#ffffff', '#f4f4f4', '#e6e6e6', '#0a0a0a', '#0a0a0a'] },
    { id: 'dark', base: 'dark', sample: ['#1c1c1f', '#252529', '#333338', '#f2f2f4', '#f2f2f4'] },
  ],
}))

const html = () => renderToStaticMarkup(<ThemeStep onDone={() => {}} />).replaceAll('&#x27;', "'")

describe('the first start asks how HPC Hub looks', () => {
  it('shows every theme, the one in use marked, and Continue', () => {
    const out = html()
    expect(out).toContain('How should HPC Hub look?')
    for (const name of ['System', 'Light', 'Dark']) expect(out).toContain(`>${name}<`)
    expect(out.match(/aria-pressed="true"/g)).toHaveLength(1)
    expect(out).toMatch(/aria-pressed="true"[^]*?Dark<svg[^>]*aria-label="Chosen"/)
    expect(out).toContain('You can change this later in Settings.')
    expect(out).toContain('>Continue<')
  })
  it('comes before the clusters question, on the first start only', () => {
    expect(app).toContain("const [looked, setLooked] = useState(false)")
    expect(app).toContain(': looked ? <Welcome status={setup} onDone={setOnboard} />')
    // only once the kept theme is read: read later, it painted over the one just picked
    expect(app).toContain(': prefsRead ? <ThemeStep onDone={() => setLooked(true)} /> : null}')
    expect(app.split('<ThemeStep').length).toBe(2)  // once: a cluster turned on in Settings signs in straight away
  })
})
