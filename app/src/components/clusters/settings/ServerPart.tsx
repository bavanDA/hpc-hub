import { t } from '../../../i18n'
import type { Cluster, SettingsInfo } from '../../../types/clusters'
import { ChoiceRow } from '../../e/ChoiceRow'
import { Field } from '../../e/Field'
import { List } from '../../e/List'
import { NumberRow } from '../../e/NumberRow'
import { Section } from '../../e/Section'
import { Segments } from '../../e/Segments'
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
  return <>
    <div className="px-5">
      <Field label={t('clusters.settings.server.host')} value={d.host} placeholder="login.example.edu"
        onChange={(e) => up({ host: e.target.value.trim() })} />
    </div>
    <div className="pt-3"><List>
      <NumberRow label={t('clusters.settings.server.sshPort')} unit="" showUnit={false} value={d.port ?? 22} max={65535}
        onChange={(port) => up({ port })} />
    </List></div>
    <Section title={t('clusters.settings.server.vpn')}>
      <ToggleRow label={t('clusters.settings.server.useVpn')} checked={v.enabled}
        onChange={(enabled) => upVpn({ enabled })} />
    </Section>
    {v.enabled && <>
      <div className="px-5 pt-3">
        <Field label={t('clusters.settings.server.gateway')} value={v.gateway} placeholder="vpn.example.edu"
          onChange={(e) => upVpn({ gateway: e.target.value })} />
        {signIn.length > 1 && <div className="py-1.5">
          <p className="mb-1.5 text-sm text-dim">{t('clusters.settings.server.signInWith')}</p>
          <Segments label={t('clusters.settings.server.signInWith')} value={v.browser ?? ''} options={signIn}
            onChange={(browser) => upVpn({ browser })} />
        </div>}
      </div>
      <div className="pt-4"><List>
        <Choice label={t('clusters.settings.server.protocol')} value={protocol} onChange={(p) => upVpn({ protocol: p })}
          options={[...new Set([...(info?.protocols ?? []), protocol])].map((p) => ({ value: p, label: p }))} />
        <ToggleRow label={t('clusters.settings.server.splitTunnel')} sub={t('clusters.settings.server.splitTunnelSub')}
          checked={v.split_tunnel ?? true} onChange={(split_tunnel) => upVpn({ split_tunnel })} />
      </List></div>
      <div className="px-5 pt-3">
        {(v.split_tunnel ?? true) && <>
          <Field label={t('clusters.settings.server.domains')} value={v.domains ?? ''} placeholder="example.edu"
            onChange={(e) => upVpn({ domains: e.target.value })} />
          <Field label={t('clusters.settings.server.networks')} value={v.routes ?? ''} placeholder="10.0.0.0/16"
            onChange={(e) => upVpn({ routes: e.target.value })} />
        </>}
        <Field label={t('clusters.settings.server.userAgent')} value={v.useragent ?? ''}
          onChange={(e) => upVpn({ useragent: e.target.value })} />
        <Field label={t('clusters.settings.server.group')} value={v.authgroup ?? ''}
          onChange={(e) => upVpn({ authgroup: e.target.value })} />
      </div>
      <Section title={t('clusters.settings.server.vpnLogin')}>
        <ToggleRow label={t('clusters.settings.server.sameLogin')} checked={v.same_login_as_ssh ?? true}
          onChange={(same_login_as_ssh) => upVpn({ same_login_as_ssh })} />
      </Section>
    </>}
    {ownVpnLogin(v) && <div className="px-5 pt-2">
      <Field label={t('clusters.settings.server.vpnUsername')} value={vpnLogin.user} placeholder="jdoe@example.edu"
        onChange={(e) => vpnLogin.setUser(e.target.value)} />
      <Field label={t('clusters.settings.server.vpnPassword')} type="password" value={vpnLogin.password}
        onChange={(e) => vpnLogin.setPassword(e.target.value)}
        placeholder={vpnLogin.saved ? copy.saved : t('clusters.settings.server.samePassword')} />
    </div>}
  </>
}
