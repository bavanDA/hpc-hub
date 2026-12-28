// Where a link or picture in Markdown may go. A file on a cluster or an agent's reply is never trusted: only web
// pages, mail and places next to the file count. javascript:, file:, data: and every other kind is dropped.

import { resolve } from '../chat/paths'

/** The URL as it may stay in the page, or '' when it may not: http, https, mailto, or no scheme at all. */
export function safeUrl(url: string): string {
  // browsers drop tabs, line breaks and spaces inside a scheme ("java\tscript:"), so they are read without them
  // eslint-disable-next-line no-control-regex
  const plain = url.replace(/[\u0000- \u007f]/g, '')
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(plain)
  if (!scheme) return plain.startsWith('//') ? '' : url.trim()  // //host is a web address without its scheme
  return /^(https?|mailto)$/i.test(scheme[1]) ? url.trim() : ''
}

export type Target =
  | { kind: 'web'; url: string }
  | { kind: 'mail'; url: string }
  | { kind: 'anchor'; id: string }
  | { kind: 'file'; path: string; line?: number }

/** A relative or absolute path from a link, joined to the folder of the file it is in (dir); null without one. */
export function filePath(href: string, dir?: string): { path: string; line?: number } | null {
  const hash = href.indexOf('#')
  const frag = hash >= 0 ? href.slice(hash + 1) : ''
  let rest = hash >= 0 ? href.slice(0, hash) : href
  const tail = rest.split(/[\n\r\u2028\u2029]/).at(-1)!, query = tail.indexOf('?')
  if (query >= 0) rest = rest.slice(0, rest.length - tail.length + query)
  try { rest = decodeURIComponent(rest) } catch { /* quiet: a stray % stays as written */ }
  if (!rest) return null
  const absolute = rest.startsWith('/') || rest === '~' || rest.startsWith('~/')
  if (!absolute && !dir) return null
  const line = Number(/^L(\d+)/.exec(frag)?.[1]) || undefined
  return { path: resolve(rest, dir ?? ''), ...(line ? { line } : {}) }
}

/** What a link does: open a web page or a mail, jump in the page, open a file next to this one, or nothing. */
export function linkTarget(href: string | undefined, dir?: string): Target | null {
  const url = safeUrl(href ?? '')
  if (!url) return null
  if (/^https?:/i.test(url)) return { kind: 'web', url }
  if (/^mailto:/i.test(url)) return { kind: 'mail', url }
  if (url.startsWith('#')) return url.length > 1 ? { kind: 'anchor', id: url.slice(1) } : null
  const f = filePath(url, dir)
  return f ? { kind: 'file', ...f } : null
}

/** A picture: one next to the file is read from the cluster; a web one is never fetched (its words show as a
 *  link instead); data: and the rest show nothing but their words. */
export function imageSource(src: string | undefined, dir?: string):
  { kind: 'file'; path: string } | { kind: 'web'; url: string } | null {
  const url = safeUrl(src ?? '')
  if (!url) return null
  if (/^https?:/i.test(url)) return { kind: 'web', url }
  if (/^mailto:/i.test(url) || url.startsWith('#')) return null
  const f = filePath(url, dir)
  return f ? { kind: 'file', path: f.path } : null
}

/** A heading's id for #links inside the page: lower case, spaces as dashes, as GitHub makes them. */
export function slug(text: string): string {
  return text.trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').replace(/\s/g, '-')
}
