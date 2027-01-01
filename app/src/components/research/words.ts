// What each row of the Tools sheet says. Short plain sentences.
import { t, tn } from '../../i18n'
import type { GlobusStatus } from '../../types/globus'
import type { AgentTool, Research } from '../../types/research'
import type { Work } from './work'

export type Dot = 'ok' | 'warn' | 'off'
/** text, then strong in bold, then after */
export type Line = { dot: Dot; text: string; strong?: string; after?: string }

/** A text with one slot in bold: the Line's text before it, strong, and after. */
function bold(text: string, slot: string, strong: string): { text: string; strong: string; after: string } {
  const at = text.indexOf(`{${slot}}`)
  return { text: text.slice(0, at), strong, after: text.slice(at + slot.length + 2) }
}

/** Parts of a row's line, joined with a middle dot. */
const parts = (...p: (string | false | undefined)[]) => p.filter(Boolean).join(' · ')

export function ghLine(g: Research['gh']): Line {
  if (!g.installed) return { dot: 'off', text: t('terminals.research.line.ghNotInstalled') }
  if (!g.signed_in) {
    return { dot: 'warn', text: parts(g.version ? t('terminals.research.line.ghInstalled', { version: g.version }) : t('terminals.research.line.installed'), t('terminals.research.line.notSignedIn')) }
  }
  const version = g.version
  if (g.user) {
    return { dot: 'ok', ...bold(version ? t('terminals.research.line.ghSignedInAsVersion', { version }) : t('terminals.research.line.ghSignedInAs'), 'user', `@${g.user}`) }
  }
  return { dot: 'ok', text: version ? t('terminals.research.line.ghSignedInVersion', { version }) : t('terminals.research.line.signedIn') }
}

export function gitLine(g: Research['git']): Line {
  if (!g.installed) return { dot: 'off', text: t('terminals.research.line.gitMissing') }
  if (g.name && g.email) return { dot: 'ok', ...bold(t('terminals.research.line.gitBoth', { email: g.email }), 'name', g.name) }
  if (g.name) return { dot: 'warn', text: t('terminals.research.line.gitNoEmail', { name: g.name }) }
  if (g.email) return { dot: 'warn', text: t('terminals.research.line.gitNoName', { email: g.email }) }
  return { dot: 'warn', text: t('terminals.research.line.gitNotSet') }
}

export function leanLine(l: Research['lean']): Line {
  if (!l.installed) return { dot: 'off', text: t('terminals.research.line.notInstalled') }
  const lean = l.version ? t('terminals.research.line.lean', { version: l.version }) : t('terminals.research.line.noLean')
  return { dot: 'ok', text: l.elan ? t('terminals.research.line.withElan', { lean, elan: l.elan }) : lean }
}

export function uvLine(u: Research['uv']): Line {
  if (!u.installed) return { dot: 'off', text: t('terminals.research.line.notInstalled') }
  return { dot: 'ok', text: u.version ? t('terminals.research.line.uvVersion', { version: u.version }) : t('terminals.research.line.uvInstalled') }
}

export function condaLine(c: Research['conda']): Line {
  const found = [...c.found.map((f) => (c.home && f.startsWith('micromamba') ? t('terminals.research.line.inHome', { what: f }) : f))]
  if (!c.found.length && c.home) found.push(t('terminals.research.line.inHome', { what: c.home }))
  if (c.modules.length) found.push(t('terminals.research.line.module', { names: c.modules.join(', ') }))
  return found.length ? { dot: 'ok', text: parts(...found) } : { dot: 'off', text: t('terminals.research.line.notFound') }
}

export function agentLine(a: AgentTool): Line {
  const chats = a.chats > 0 && tn('terminals.research.line.chats', a.chats)
  if (!a.installed) return { dot: 'off', text: parts(t('terminals.research.line.notInstalled'), a.chats > 0 && tn('terminals.research.line.chatsKept', a.chats)) }
  if (!a.signed_in) {
    return { dot: 'warn', text: parts(a.version ? t('terminals.research.line.installedVersion', { version: a.version }) : t('terminals.research.line.installed'),
      t('terminals.research.line.notSignedIn'), chats) }
  }
  return { dot: 'ok', text: parts(t('terminals.research.line.signedIn'), a.version, chats) }
}

const NOW = { install: 'terminals.research.work.installing', update: 'terminals.research.work.updating',
  signin: 'terminals.research.work.signingIn', signout: 'terminals.research.work.signingOut' } as const

/** A row's line while its work runs. */
export const workLine = (w: Work): Line => ({ dot: 'warn', text: w.step === 'ask' ? t('terminals.research.work.signOutQuestion')
  : w.step === 'fail' ? t('terminals.research.work.notDone') : w.step === 'signin' ? t('terminals.research.work.signingIn')
    : t(NOW[w.kind]) })

/** The Update button's words for a newer version ("Update to 2.1.348"), or "" when there is none: no button. */
export const updateTo = (version: string) => (version ? t('terminals.research.sheet.updateTo', { version }) : '')

/** "Checked just now", "Checked 5 min ago". */
export function checkedWords(checked: number, now = Date.now() / 1000): string {
  const min = Math.floor((now - checked) / 60)
  if (min < 1) return t('terminals.research.line.checkedNow')
  if (min < 60) return t('terminals.research.line.checkedMinutes', { minutes: min })
  return t('terminals.research.line.checkedHours', { hours: Math.floor(min / 60) })
}

// github.com's page for a new fine-grained token: you pick the repositories, the permissions and when it expires
export const NEW_TOKEN_URL = 'https://github.com/settings/personal-access-tokens/new'
export const looksLikeToken = (token: string) => /^(github_pat_|ghp_)\w{20,250}$/.test(token.trim())

export type GlobusStep = 'open' | 'signin' | 'pick' | 'setup'

/** The Globus row (2026-12-08, the owner: see in Tools whether Globus is set up for this cluster). From what the app
 * already knows (globus.status): signed in to Globus, the cluster's collection, and whether it asked for a sign-in. */
export function globusLine(g: GlobusStatus, cluster: string): { line: Line; step: GlobusStep } {
  if (!g.client_id || !g.signed_in) return { line: { dot: 'off', text: t('terminals.research.line.globusOff') }, step: 'setup' }
  const c = g.clusters.find((x) => x.id === cluster)
  if (!c?.collection_id) return { line: { dot: 'warn', text: t('terminals.research.line.globusPick') }, step: 'pick' }
  const collection = c.collection_name || c.collection_id
  const want = g.wants.find((w) => w.cluster === cluster)
  if (want) {
    const text = want.domains.length
      ? t('terminals.research.line.globusDomain', { collection: '{collection}', domain: want.domains.join(', ') })
      : t('terminals.research.line.globusConsent', { collection: '{collection}' })
    return { line: { dot: 'warn', ...bold(text, 'collection', collection) }, step: 'signin' }
  }
  return { line: { dot: 'ok', ...bold(t('terminals.research.line.globusReady', { collection: '{collection}' }), 'collection', collection) },
    step: 'open' }
}
