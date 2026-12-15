// Settings, Clusters: Where to use the VPN, for Connect VPN only (vpnOnly.ts says what each choice is).
import { t, tx } from '../../i18n'
import { ROW } from '../e/styles'
import { Tick } from '../e/Tick'
import { VPN_ONLY_FOR, VPN_ONLY_WORDS, type VpnOnlyFor } from './vpnOnly'

/** The two choices, one ticked; picking the other one saves it (onChange). An unknown value ticks none. */
export function VpnOnlyChoice({ value, onChange }: { value: VpnOnlyFor; onChange: (v: VpnOnlyFor) => void }) {
  return (
    <div role="radiogroup" aria-label={t('app.settings.vpnOnly.title')}>
      <p className="border-b border-line px-5 py-2 text-sm text-dim">
        {tx('app.settings.vpnOnly.intro', { button: <b>{t('clusters.card.connectVpnOnly')}</b> })}</p>
      {VPN_ONLY_FOR.map((v) => (
        <button key={v} type="button" role="radio" aria-checked={value === v}
          onClick={() => { if (value !== v) onChange(v) }} className={`${ROW} hover:bg-hover active:bg-pressed`}>
          <span className="min-w-0 flex-1 break-words">
            <span className="block">{t(VPN_ONLY_WORDS[v][0])}</span>
            <span className="block text-sm text-dim">{t(VPN_ONLY_WORDS[v][1])}</span>
          </span>
          <Tick on={value === v} />
        </button>
      ))}
    </div>
  )
}
