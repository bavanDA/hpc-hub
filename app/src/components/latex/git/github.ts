// GitHub turned down git's sign-in (kind "github-auth"): a short guide to sign in with gh, GitHub's own tool, which
// the Papers' git then uses for github.com. The sign-in runs on the same page (GhGuide.tsx).

import { t } from '../../../i18n'

export const GITHUB_AUTH = 'github-auth'

/** How gh is on the cluster: not installed, not signed in, or signed in as an account with no access. */
export type GhState = 'missing' | 'signed-out' | 'no-access'
export type GhDetails = { gh: GhState; account: string; repo: string; at: number }  // at: when GitHub turned it down
export type GhGuide = { title: string; steps: string[]; button: string; setupGit: string }

const STATES: GhState[] = ['missing', 'signed-out', 'no-access']

/** The details of a github-auth error; null for any other error. */
export function ghDetails(kind?: string, details?: unknown): GhDetails | null {
  if (kind !== GITHUB_AUTH) return null
  const d = (details && typeof details === 'object' ? details : {}) as Record<string, unknown>
  const gh = STATES.includes(d.gh as GhState) ? d.gh as GhState : 'signed-out'
  return { gh, account: typeof d.account === 'string' ? d.account : '',
    repo: typeof d.repo === 'string' ? d.repo : '', at: Date.now() }
}

export function ghGuide(d: Omit<GhDetails, 'at'>): GhGuide {
  const back = t('latex.git.github.back')
  const repo = d.repo || t('latex.git.github.thisRepo')
  const setupGit = t('latex.git.github.setupGit', { command: 'gh auth setup-git', file: '~/.gitconfig' })
  if (d.gh === 'missing') {
    return { title: t('latex.git.github.title'), button: t('latex.git.github.install'), setupGit, steps: [
      t('latex.git.github.turnedDown', { repo }), t('latex.git.github.canInstall'), back] }
  }
  if (d.gh === 'signed-out') {
    return { title: t('latex.git.github.title'), button: t('latex.git.github.signIn'), setupGit, steps: [
      t('latex.git.github.notSignedIn', { repo }), t('latex.git.github.signInHere'), back] }
  }
  const who = d.account || t('latex.git.github.yourAccount')
  return { title: t('latex.git.github.noAccessTitle', { who, repo }), button: t('latex.git.github.signIn'), setupGit, steps: [
    t('latex.git.github.noAccess', { who, repo }), t('latex.git.github.askOwner', { repo, who }), t('latex.git.github.otherAccount')] }
}
