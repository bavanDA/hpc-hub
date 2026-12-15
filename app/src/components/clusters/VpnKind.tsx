// A card's VPN only says which VPN is up (2026-12-15, owner): HPC Hub's own, which only HPC Hub uses, with a line on
// where to pick the whole computer instead, or the computer's (Settings, Clusters: Where to use the VPN). The phone
// shows the label only: its VPN is always HPC Hub's own, and it has no such setting.
import { t, type TextKey } from '../../i18n'
import type { Session } from '../../types/clusters'

const LABEL: Record<'hpc_hub' | 'computer', [TextKey, TextKey]> = {
  hpc_hub: ['clusters.card.vpnKind.hubOnly', 'phone.clusters.card.vpnKind.hubOnly'],
  computer: ['clusters.card.vpnKind.computer', 'phone.clusters.card.vpnKind.computer'],
}

/** Nothing without a kind (an older backend, or no VPN only). */
export function VpnKind({ kind, phone = false }: { kind?: Session['vpn_kind']; phone?: boolean }) {
  if (kind !== 'hpc_hub' && kind !== 'computer') return null
  return (
    <div className="flex flex-col items-start gap-1">
      <span className="rounded-full bg-pill px-2 py-px text-xs font-semibold text-dim">{t(LABEL[kind][phone ? 1 : 0])}</span>
      {kind === 'hpc_hub' && !phone && <p className="text-sm text-dim">{t('clusters.card.vpnKind.hubOnlyNote')}</p>}
    </div>
  )
}
