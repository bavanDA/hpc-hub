// A card on VPN only says which VPN is up (2026-12-15, owner), from the session's vpn_kind (api/hub.py session_json).
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'
import card from '../ClusterCard.tsx?raw'
import phoneCard from '../../../../mobile/src/parts/ClusterCard.tsx?raw'
import { VpnKind } from './VpnKind'

const html = (node: ReactNode) => renderToStaticMarkup(node).replaceAll('&#x27;', "'")
const C = en.clusters.card.vpnKind

describe("the card's VPN label", () => {
  it("HPC Hub's own VPN: its label, and where to pick the whole computer for the browser", () => {
    const page = html(<VpnKind kind="hpc_hub" />)
    expect(page).toContain('VPN on · HPC Hub only')
    expect(page).toContain("Your browser doesn't use the VPN. To change this, select Whole computer in Settings &gt; Clusters.")
  })

  it("the computer's VPN: its label only", () => {
    const page = html(<VpnKind kind="computer" />)
    expect(page).toContain('VPN on · Whole computer')
    expect(page).not.toContain(C.hubOnlyNote.slice(0, 20))
  })

  it('nothing from an older backend, or without VPN only', () => {
    expect(html(<VpnKind />)).toBe('')
    expect(html(<VpnKind kind="" />)).toBe('')
  })

  it('the phone shows the label without the Settings line (it has no such setting)', () => {
    const page = html(<VpnKind kind="hpc_hub" phone />)
    expect(page).toContain(en.phone.clusters.card.vpnKind.hubOnly)
    expect(page).not.toContain('Settings')
  })

  it('both cards show it on VPN only', () => {
    expect(card).toContain('{vpnOnly && <VpnKind kind={s.vpn_kind} />}')
    expect(phoneCard).toContain('{vpnOnly && <VpnKind kind={s.vpn_kind} phone />}')
  })
})
