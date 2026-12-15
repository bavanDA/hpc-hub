// Settings, Clusters: Where to use the VPN (2026-12-15, owner). HPC Hub only is the default; picking the other choice
// saves it through preferences.set, as every other setting does.
import { isValidElement, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import prefs from './Preferences.tsx?raw'
import demo from '../../demo/app.ts?raw'
import { VpnOnlyChoice } from './VpnOnlyChoice'
import { vpnOnlyWords, type VpnOnlyFor } from './vpnOnly'

type El = ReactElement<{ children?: unknown; role?: string; onClick?: () => void; 'aria-checked'?: boolean }>
const V = en.app.settings.vpnOnly
const html = (value: VpnOnlyFor) => renderToStaticMarkup(<VpnOnlyChoice value={value} onChange={() => {}} />)
  .replaceAll('&#x27;', "'")

function radios(node: unknown): El[] {
  if (Array.isArray(node)) return node.flatMap(radios)
  if (!isValidElement(node)) return []
  const el = node as El
  return [...(el.props.role === 'radio' ? [el] : []), ...radios(el.props.children)]
}

describe('Where to use the VPN', () => {
  it('says what VPN only is, and both choices with what each means', () => {
    const page = html('hpc_hub')
    expect(page).toContain("<b>Connect VPN only</b> in the cluster card's menu")
    expect(page).toContain("starts the university VPN without signing you in to the cluster.")
    for (const words of [V.hubOnly, V.hubOnlyNote, V.computer, V.computerNote]) expect(page).toContain(words)
    expect(V.hubOnlyNote).toBe("No administrator permission is needed. Your browser and other programs don't use the VPN.")
    expect(V.computer).toBe('Whole computer')
    expect(JSON.stringify(V)).not.toMatch(/[–—]|QoS/)
  })

  it('ticks the one chosen', () => {
    const drawn = radios(VpnOnlyChoice({ value: 'computer', onChange: () => {} }) as El)
    expect(drawn.map((r) => r.props['aria-checked'])).toEqual([false, true])
    expect(html('hpc_hub').match(/aria-checked="true"/g)).toHaveLength(1)
  })

  it('picking the other choice saves it; picking the chosen one does nothing', () => {
    const saved: VpnOnlyFor[] = []
    const [hub, whole] = radios(VpnOnlyChoice({ value: 'hpc_hub', onChange: (v) => saved.push(v) }) as El)
    hub.props.onClick!()
    whole.props.onClick!()
    expect(saved).toEqual(['computer'])
  })

  it('is drawn on the Clusters page, saved with preferences.set, HPC Hub only when the backend sends none', () => {
    expect(prefs).toContain("value={prefs.vpn_only_for ?? 'hpc_hub'} onChange={(vpn_only_for) => save({ vpn_only_for })}")
    expect(prefs).toContain("vpnOnly: t('app.settings.vpnOnly.note')")
    expect(demo).toContain("vpn_only_for: 'hpc_hub'")
  })

  it('is found by search in its own words', () => {
    expect(vpnOnlyWords()).toContain('Whole computer')
    expect(vpnOnlyWords()).toContain('Where to use the VPN')
  })
})
