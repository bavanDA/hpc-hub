import { t } from '../../i18n'
import type { Link } from '../../types/terminals'

// copy: the button copies the code instead of opening the link; forward: it brings a page on the cluster here first;
// file: it brings an .html file (and what it uses) here and opens it
export type LinkBanner = { text: string; button: string; copy?: boolean; forward?: boolean; file?: boolean }

export const mayHaveLinks = (text: string) => /https?:\/\/|pairing\s*code|\.html?\b/i.test(text)

export function linkBanner(link: Link, copied: boolean, where = ''): LinkBanner | null {
  switch (link.kind) {
    case 'tunnel': return { text: t('terminals.links.tunnel', { tunnel: link.tunnel ?? '' }), button: t('terminals.links.openInBrowser') }
    case 'device-login':
      return { text: link.code
        ? t(copied ? 'terminals.links.signInCopied' : 'terminals.links.signIn', { code: link.code })
        : t('terminals.links.signInBrowser'),
        button: t('terminals.links.openSignIn') }
    case 'remote': return { text: t('terminals.links.remote'), button: t('common.open') }
    case 'local-web': return {  // Jupyter, TensorBoard, a website's dev server...: open it in this computer's browser
      text: link.port ? t('terminals.links.webPagePort', { where: where || t('terminals.links.theCluster'), port: link.port })
        : t('terminals.links.webPage', { where: where || t('terminals.links.theCluster') }),
      button: t('terminals.links.openHere'), forward: true }
    case 'pair': return {
      text: t('terminals.links.pair', { code: link.code }),
      button: t('terminals.links.copyCode'), copy: true }
    case 'page': return { text: t('terminals.links.page', { name: pageName(link.url) }), button: t('terminals.links.openInBrowser'), file: true }
    default: return null
  }
}

/** The same page named twice (docs/r.html, then /scratch/me/proj/docs/r.html) is one banner. It opens the path that
 * says the most: a full one over a relative one, then the longer. */
export function betterPagePath(known: string, next: string): string {
  const rank = (p: string) => (p.startsWith('/') || p.startsWith('~/') ? 2 : 1)
  if (rank(next) !== rank(known)) return rank(next) > rank(known) ? next : known
  return next.length > known.length ? next : known
}

export const pageName = (path: string) => path.split('/').pop() ?? path

/** Do two paths name the same page as far as they say (docs/r.html and /scratch/jdoe/proj/docs/r.html do)? */
export function samePage(a: string, b: string): boolean {
  const parts = (p: string) => p.replace(/^(\.\/)+/, '').split('/').filter(Boolean)
  const [x, y] = [parts(a), parts(b)]
  const [short, long] = x.length <= y.length ? [x, y] : [y, x]
  return short.every((part, i) => part === long[long.length - short.length + i])
}
