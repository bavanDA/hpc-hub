// Markdown as a page: README files on the Code and Files pages, agents' chats and Ask answers (one look for all,
// with the editor's code colors and KaTeX math). React elements only, never an HTML string: HTML typed in the text
// shows as text, and only web, mail and relative links work (safe.ts).
import 'katex/dist/katex.min.css'
import './markdown.css'

import type { Element, ElementContent } from 'hast'
import { Check, ExternalLink } from 'lucide-react'
import { memo, useMemo, type ReactNode } from 'react'
import Markdown, { type Components, type Options } from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'

import { t } from '../../i18n'
import { openLink, openSystem } from '../app/openLink'
import type { Spot } from '../chat/paths'
import { CodeBlock, type Look } from './CodeBlock'
import { CHAT_REMARK, rehypeDir, rehypeLines, rehypeMarks, remarkTidy } from './plugins'
import { RemoteImage } from './RemoteImage'
import { ReplyPicture } from '../chat/pictures'
import { imageSource, linkTarget, safeUrl, slug } from './safe'
import { texDelims } from './tex'

export type { Look }
/** Where the Markdown file is: its pictures and links to files next to it are read from there. */
export type Source = { cluster: string; dir: string }

export type MarkdownProps = {
  text: string
  look?: Look           // page: a file; compact: the Files page's narrow pane; chat: an agent's reply
  source?: Source
  lines?: boolean       // blocks say which source lines they came from (Split)
  find?: string         // marked wherever it shows (the chat's Ctrl+F)
  phone?: boolean
  onSpot?: (s: Spot) => void                         // a path in an agent's reply, clicked
  onOpenFile?: (path: string, line?: number) => void  // a link to a file next to this one, clicked
  className?: string
}

// KaTeX makes the markup from the TeX alone: \href and the other trusted commands stay off, and big or endless
// macros are cut short
const KATEX = { strict: 'ignore' as const, trust: false, maxSize: 20, maxExpand: 200 }

function textOf(node: Element | ElementContent | undefined): string {
  if (!node) return ''
  if (node.type === 'text') return node.value
  return 'children' in node ? node.children.map((c) => textOf(c as ElementContent)).join('') : ''
}

/** The data-* attributes a block got from the plugins (data-line, data-end), for the box drawn around it. */
const dataOf = (props: object) => Object.fromEntries(Object.entries(props).filter(([k]) => k.startsWith('data-')))

const go = (fn: () => void) => (e: React.MouseEvent) => { e.preventDefault(); fn() }

function MarkdownViewInner({ text, look = 'page', source, lines = false, find = '', phone = false, onSpot, onOpenFile,
  className = '' }: MarkdownProps) {
  const md = useMemo(() => texDelims(text), [text])
  const remark = useMemo((): Options['remarkPlugins'] =>
    onSpot ? CHAT_REMARK : [remarkGfm, remarkMath, remarkTidy], [onSpot])
  const rehype = useMemo((): Options['rehypePlugins'] => [
    ...(find ? [[rehypeMarks, { query: find }] as [typeof rehypeMarks, { query: string }]] : []),
    ...(lines ? [rehypeLines] : []),
    ...(look === 'chat' ? [[rehypeDir, { find: !!find }] as [typeof rehypeDir, { find: boolean }]] : []),
    [rehypeKatex, KATEX],
  ], [find, lines, look])

  const components = useMemo((): Components => {
    const heading = (Tag: 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6') =>
      function H({ node, children, ...rest }: { node?: Element; children?: ReactNode }) {
        return <Tag {...rest} id={look === 'chat' ? undefined : slug(textOf(node))}>{children}</Tag>
      }
    return {
      a({ node, href, children, ...rest }) {
        const spot = node?.properties?.dataSpot
        if (typeof spot === 'string' && onSpot) {
          const s = JSON.parse(spot) as Spot
          return <a {...rest} href="#" data-spot={spot} title={t('code.markdown.openInCode', { path: s.path })} className="md-path"
            onClick={go(() => onSpot(s))}>{children}</a>
        }
        const to = linkTarget(href, source?.dir)
        if (!to) return <span className="md-dead" title={t('code.markdown.deadLink')}>{children}</span>
        if (to.kind === 'web' || to.kind === 'mail') {
          // on a page a web link has an arrow; a short one keeps it on its line (a long address may wrap)
          const arrow = to.kind === 'web' && look === 'page'
          return <a {...rest} href={to.url} data-url={to.url}
            title={to.kind === 'web' && look !== 'chat' ? t('code.markdown.opensInBrowser', { url: to.url }) : to.url}
            style={arrow && textOf(node).length <= 32 ? { whiteSpace: 'nowrap' } : undefined}
            onClick={go(() => void (to.kind === 'web' ? openLink(to.url) : openSystem(to.url)))}>
            {children}{arrow && <ExternalLink size={12} className="md-ext" aria-hidden />}</a>
        }
        if (to.kind === 'anchor') {
          return <a {...rest} href={`#${to.id}`} onClick={go(() => {
            const el = document.getElementById(to.id) ?? document.getElementById(slug(to.id))
            el?.scrollIntoView({ block: 'start' })
          })}>{children}</a>
        }
        if (!onOpenFile) return <span className="md-dead" title={to.path}>{children}</span>
        return <a {...rest} href="#" title={t('code.markdown.openInCode', { path: to.path })}
          onClick={go(() => onOpenFile(to.path, to.line))}>
          {children}</a>
      },
      img({ src, alt = '', title }) {
        const s = imageSource(typeof src === 'string' ? src : '', source?.dir)
        if (s?.kind === 'file' && source && look === 'chat') return <ReplyPicture cluster={source.cluster} path={s.path} alt={alt} />
        if (s?.kind === 'file' && source) return <RemoteImage cluster={source.cluster} path={s.path} alt={alt} title={title} />
        if (s?.kind === 'web') {
          return <a href={s.url} data-url={s.url} title={t('code.markdown.webPicture', { url: s.url })}
            onClick={go(() => void openLink(s.url))}>
            {alt || s.url}</a>
        }
        return <span className="md-img-missing">{alt}</span>
      },
      pre({ node, children, ...rest }) {
        const code = node?.children.find((c): c is Element => c.type === 'element' && c.tagName === 'code')
        const cls = code?.properties?.className
        const info = (Array.isArray(cls) ? cls.map(String) : []).find((c) => c.startsWith('language-'))?.slice(9) ?? ''
        const value = textOf(code).replace(/\n$/, '')
        const marked = !!find && value.toLowerCase().includes(find.toLowerCase())
        return <div {...dataOf(rest)}><CodeBlock code={value} info={info} look={look} phone={phone} marked={marked}>{children}</CodeBlock></div>
      },
      input({ type, checked }) {
        if (type !== 'checkbox') return null
        return <span className="md-check" role="checkbox" aria-checked={!!checked} aria-disabled="true"
          data-on={checked ? '' : undefined}>{checked && <Check size={12} strokeWidth={3} />}</span>
      },
      table({ children, ...rest }) {
        return <div className="md-table" {...dataOf(rest)}><table>{children}</table></div>
      },
      h1: heading('h1'), h2: heading('h2'), h3: heading('h3'), h4: heading('h4'), h5: heading('h5'), h6: heading('h6'),
    }
  }, [look, source, find, phone, onSpot, onOpenFile])

  return (
    <div className={`md md-${look} ${className}`}>
      <Markdown remarkPlugins={remark} rehypePlugins={rehype} components={components} urlTransform={safeUrl}>{md}</Markdown>
    </div>
  )
}

export const MarkdownView = memo(MarkdownViewInner)
export default MarkdownView
