import { t, type TextKey } from '../../i18n'
import type { Cluster, KeyTest } from '../../types/clusters'

type Named = Pick<Cluster, 'name' | 'org'>

/** Where "What's an SSH key?" goes when the cluster names no guide of its own. */
export const KEY_HELP = 'https://docs.github.com/en/authentication/connecting-to-github-with-ssh/about-ssh'
const SHORT = new Map<string, string>()  // full name -> short, for places that only have the name

/** Learn each cluster's short name (clusters/store.ts does it once the list loads). */
export function rememberShort(clusters: Pick<Cluster, 'name' | 'short'>[]) {
  for (const c of clusters) if (c.short) SHORT.set(c.name, c.short)
}

/** "Wulver" for "Wulver (NJIT)", "Yale" for "Yale Bouchet". */
export const shortName = (c: { name: string; short?: string }) =>
  c.short || SHORT.get(c.name) || c.name.split(' (')[0]
/** "Yale": the org, else the short name. */
export const who = (c: Named) => c.org || shortName(c)
/** Where "What's an SSH key?" goes: the cluster's own guide, else GitHub's. */
export const keyHelp = (c: Pick<Cluster, 'key_help'>) => c.key_help || KEY_HELP

/** The sign-in test's words by its reason (hpc_hub/core/my_key.py). */
export const KEY_TEST: Record<NonNullable<KeyTest['reason']>, TextKey> = {
  ok: 'clusters.login.test.ok', not_yet: 'clusters.login.test.notYet', no_vpn: 'clusters.login.test.noVpn',
  unreachable: 'clusters.login.test.unreachable', host_key: 'clusters.login.test.hostKey',
  new_key: 'clusters.login.test.newKey', unfinished: 'clusters.login.test.unfinished', no_ssh: 'clusters.login.test.noSsh',
}

/** What the sign-in test found, in the app's language; the backend's words for a reason this app doesn't know. */
export function keyTestText(test: KeyTest, org: string) {
  const key = test.reason && Object.hasOwn(KEY_TEST, test.reason) ? KEY_TEST[test.reason] : null
  return key ? t(key, { who: org, last: test.last ?? '' }).trim() : test.text
}

/** "Found on this computer (id_ed25519)": where the key came from. phone: the phone's own words. */
export function keyLine(how: 'found' | 'made' | 'picked', file: string, phone = false) {
  return t(how === 'made' ? 'clusters.login.keyMade' : how === 'picked' ? 'clusters.login.keyPicked'
    : phone ? 'phone.clusters.key.keyFound' : 'clusters.login.keyFound', { file })
}

/** The sign-in screens' words, read when shown so they come in the current language. */
export const copy = {
  signIn: (c: Named) => t('clusters.login.signIn', { name: c.name }),
  get usernameHint() { return t('clusters.login.usernameHint') },
  get password() { return t('clusters.login.password') },
  get saved() { return t('clusters.login.saved') },
  get codeSetup() { return t('clusters.login.codeSetup') },
  get savedIn() { return t('clusters.login.savedIn') },
  get skip() { return t('clusters.login.skip') },
  get continue() { return t('clusters.login.continue') },
  portal: (_c: Named) => t('clusters.login.portal'),
  get orPassword() { return t('clusters.login.orPassword') },
  keyIntro: (c: Named) => t('clusters.login.keyIntro', { who: who(c) }),
  get whatsAKey() { return t('clusters.login.whatsAKey') },
  get usePassword() { return t('clusters.login.usePassword') },
  get useKey() { return t('clusters.login.useKey') },
  passwordNote: (_c: Named) => t('clusters.login.passwordNote'),
  forgetTitle: (c: Named) => t('clusters.login.forgetTitle', { short: shortName(c) }),
  forgetBody: (label: string) => t('clusters.login.forgetBody', { label }),
  get forget() { return t('clusters.login.forget') },
  get keep() { return t('clusters.login.keep') },
  get duoLate() { return t('clusters.login.duoLate') },
  get newPush() { return t('clusters.login.newPush') },
  get portalNote() { return t('clusters.login.portalNote') },
  connectVpn: (c: Named) => t('clusters.login.connectVpn', { who: who(c) }),
}
