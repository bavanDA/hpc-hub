import { ChevronDown } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../../i18n'
import type { Cluster, SettingsInfo } from '../../../types/clusters'
import { ChoiceRow } from '../../e/ChoiceRow'
import { Field } from '../../e/Field'
import { List } from '../../e/List'
import { NumberRow } from '../../e/NumberRow'
import { ToggleRow } from '../../e/ToggleRow'
import { CHROME_WINDOW } from '../chromeWindow'
import { copy } from '../loginCopy'
import { isServer } from '../server'
import { ownVpnLogin } from './changes'

export type VpnLogin = { user: string; setUser: (u: string) => void; password: string
  setPassword: (p: string) => void; saved: boolean }

/** Choice: a row that opens a list; the phone gives its own, which answers Android's Back. */
export function ServerPart({ d, info, up, vpnLogin, Choice = ChoiceRow }: {
  d: Cluster; info: SettingsInfo | null; up: (change: Partial<Cluster>) => void; vpnLogin: VpnLogin
  Choice?: typeof ChoiceRow
}) {
  const v = d.vpn
  const [more, setMore] = useState(v.enabled && !v.gateway)  // no address yet: it has to be filled in
  const upVpn = (change: Partial<Cluster['vpn']>) => up({ vpn: { ...v, ...change } })
  const win = info?.chrome_window
  const signIn: [string, string][] = [['', t('clusters.settings.server.builtInWindow')],
    ...(win && (win.offered || v.browser === win.value) ? [[win.value, CHROME_WINDOW.title] as [string, string]] : [])]
  const protocol = v.protocol ?? 'anyconnect'
  // a server you added: its name, address and port, no VPN
  if (isServer(d)) return <>
    <div className="px-5">
      <Field label={t('clusters.server.name')} value={d.name} onChange={(e) => up({ name: e.target.value })} />
      <Field label={t('clusters.addServer.address')} value={d.host} placeholder="lab.example.edu"
        onChange={(e) => up({ host: e.target.value.trim() })} />
    </div>
    <div className="pt-3"><List>
      <NumberRow label={t('clusters.addServer.port')} unit="" showUnit={false} value={d.port ?? 22} max={65535}
        onChange={(port) => up({ port })} />
    </List></div>
  </>
  const host = (
    <Field label={t('clusters.settings.server.host')} value={d.host} placeholder="login.example.edu"
      onChange={(e) => up({ host: e.target.value.trim() })} />)
  const port = (
    <NumberRow label={t('clusters.settings.server.sshPort')} unit="" showUnit={false} value={d.port ?? 22} max={65535}
      onChange={(n) => up({ port: n })} />)
  if (!v.enabled) return <>
    <div className="px-5 pb-3">{host}</div>
    <List>{port}<ToggleRow label={t('clusters.settings.server.useVpn')} checked={false}
      onChange={() => { upVpn({ enabled: true }); setMore(!v.gateway) }} /></List>
  </>
  return <>
    <div className="px-5 pb-3">{host}</div>
    <List>
      <ToggleRow label={t('clusters.settings.server.useVpn')} checked onChange={() => upVpn({ enabled: false })} />
      {signIn.length > 1 && <Choice label={t('clusters.settings.server.signInWindow')} value={v.browser === win?.value ? v.browser! : ''}
        options={signIn.map(([value, label]) => ({ value, label }))} onChange={(browser) => upVpn({ browser })} />}
      <ToggleRow label={t('clusters.settings.server.sameLogin')} checked={v.same_login_as_ssh ?? true}
        onChange={(same_login_as_ssh) => upVpn({ same_login_as_ssh })} />
    </List>
    {ownVpnLogin(v) && <div className="border-b border-line px-5 py-2">
      <Field label={t('clusters.settings.server.vpnUsername')} value={vpnLogin.user} placeholder="jdoe@example.edu"
        onChange={(e) => vpnLogin.setUser(e.target.value)} />
      <Field label={t('clusters.settings.server.vpnPassword')} type="password" value={vpnLogin.password}
        onChange={(e) => vpnLogin.setPassword(e.target.value)}
        placeholder={vpnLogin.saved ? copy.saved : t('clusters.settings.server.samePassword')} />
    </div>}
    <button type="button" aria-expanded={more} onClick={() => setMore(!more)} className="flex w-full items-center gap-3 px-5 py-3
      text-left hover:bg-hover active:bg-pressed">
      <span className="min-w-0 flex-1"><span className="block">{t('clusters.settings.server.more')}</span>
        {v.gateway && <span className="block text-sm text-dim">{t('clusters.settings.server.moreSub')}</span>}</span>
      <ChevronDown size={16} className={`shrink-0 text-dim transition-transform ${more ? 'rotate-180' : ''}`} />
    </button>
    {more && <>
      <div className="border-t border-line px-5 pt-2 pb-3">
        <Field label={t('clusters.settings.server.gateway')} value={v.gateway} placeholder="vpn.example.edu"
          onChange={(e) => upVpn({ gateway: e.target.value })} />
        <Field label={t('clusters.settings.server.group')} value={v.authgroup ?? ''}
          onChange={(e) => upVpn({ authgroup: e.target.value })} />
        <Field label={t('clusters.settings.server.userAgent')} value={v.useragent ?? ''}
          onChange={(e) => upVpn({ useragent: e.target.value })} />
      </div>
      <List>
        {port}
        <Choice label={t('clusters.settings.server.protocol')} value={protocol} onChange={(p) => upVpn({ protocol: p })}
          options={[...new Set([...(info?.protocols ?? []), protocol])].map((p) => ({ value: p, label: p }))} />
        <ToggleRow label={t('clusters.settings.server.splitTunnel')} sub={t('clusters.settings.server.splitTunnelSub')}
          checked={v.split_tunnel ?? true} onChange={(split_tunnel) => upVpn({ split_tunnel })} />
      </List>
      {(v.split_tunnel ?? true) && <div className="px-5 pt-2">
        <Field label={t('clusters.settings.server.domains')} value={v.domains ?? ''} placeholder="example.edu"
          onChange={(e) => upVpn({ domains: e.target.value })} />
        <Field label={t('clusters.settings.server.networks')} value={v.routes ?? ''} placeholder="10.0.0.0/16"
          onChange={(e) => upVpn({ routes: e.target.value })} />
      </div>}
    </>}
  </>
}
