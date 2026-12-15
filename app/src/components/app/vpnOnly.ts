// Settings, Clusters: what a cluster card's Connect VPN only connects (2026-12-15, owner). HPC Hub only, the default:
// HPC Hub's own VPN, which needs no administrator (connect/vpn_local.py). Whole computer: the system's VPN (the VPN
// helper on Windows and macOS, NetworkManager on Linux), which the browser and other programs use too. Connect always
// uses HPC Hub's own where it can, whatever this says (connect/session.py, the vpn property). Drawn by VpnOnlyChoice.
import { t, type TextKey } from '../../i18n'

export type VpnOnlyFor = 'hpc_hub' | 'computer'
export const VPN_ONLY_FOR: VpnOnlyFor[] = ['hpc_hub', 'computer']

/** Each choice's label and what it means. */
export const VPN_ONLY_WORDS: Record<VpnOnlyFor, [TextKey, TextKey]> = {
  hpc_hub: ['app.settings.vpnOnly.hubOnly', 'app.settings.vpnOnly.hubOnlyNote'],
  computer: ['app.settings.vpnOnly.computer', 'app.settings.vpnOnly.computerNote'],
}

/** What search looks in: the words as shown. */
export const vpnOnlyWords = (): string => [t('app.settings.vpnOnly.title'),
  t('app.settings.vpnOnly.intro', { button: t('clusters.card.connectVpnOnly') }),
  ...VPN_ONLY_FOR.flatMap((v) => VPN_ONLY_WORDS[v].map((k) => t(k)))].join(' ')
