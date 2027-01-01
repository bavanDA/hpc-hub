// The Tools sheet's building blocks: a row, its status line, the goes and stays lists.
import { Shield, type LucideIcon, type LucideProps } from 'lucide-react'
import { forwardRef, type ReactNode } from 'react'

import { t, type TextKey } from '../../i18n'
import type { Line } from './words'

/** GitHub's mark, drawn like the other line icons (lucide has no brand icons). */
export const GithubIcon = forwardRef<SVGSVGElement, Omit<LucideProps, 'ref'>>(({ size = 24, className }, ref) => (
  <svg ref={ref} xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width={size} height={size} fill="none"
    stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden className={className}>
    <path d="M15 22v-4a4.8 4.8 0 0 0-1-3.5c3 0 6-2 6-5.5.08-1.25-.27-2.48-1-3.5.28-1.15.28-2.35 0-3.5 0 0-1 0-3 1.5-2.64-.5-5.36-.5-8 0C6 2 5 2 5 2c-.3 1.15-.3 2.35 0 3.5A5.4 5.4 0 0 0 4 9c0 3.5 3 5.5 6 5.5-.39.49-.68 1.05-.85 1.65-.17.6-.22 1.23-.15 1.85v4" />
    <path d="M9 18c-4.51 2-5-2-7-2" />
  </svg>
)) as unknown as LucideIcon
GithubIcon.displayName = 'GithubIcon'

const DOT = { ok: 'bg-ok-dot', warn: 'bg-warn-dot', off: 'border-[1.5px] border-dim' }
const SAID: Record<Line['dot'], TextKey> = { ok: 'terminals.research.ready', warn: 'terminals.research.needsStep', off: 'terminals.research.notThere' }

export function StatusLine({ line }: { line: Line }) {
  return (
    <span className="block text-sm break-words text-dim [overflow-wrap:anywhere]">
      <span aria-hidden className={`mr-1.5 inline-block size-2 rounded-full ${DOT[line.dot]}`} />
      <span className="sr-only">{t('terminals.research.said', { state: t(SAID[line.dot]) })} </span>
      {line.text}{line.strong && <b className="font-semibold text-text">{line.strong}</b>}{line.after}
    </span>
  )
}

/** below: under the row, in the same box (a sign-in, an install's progress). */
export function ToolRow({ icon: Icon, name, line, children, below }:
  { icon: LucideIcon; name: string; line: Line; children?: ReactNode; below?: ReactNode }) {
  return (
    <li className="border-b border-line">
     <div className="flex min-h-[60px] items-center gap-3 py-2.5 pr-3 pl-4 sm:pl-5">
      <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-inset"><Icon size={20} /></span>
      <span className="min-w-0 flex-1">
        <span className="block font-semibold">{name}</span>
        <StatusLine line={line} />
      </span>
      {children && <span className="flex shrink-0 items-center gap-1">{children}</span>}
     </div>
     {below && <div className="pr-4 pb-4 pl-16 sm:pl-[68px]">{below}</div>}
    </li>
  )
}

export function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-label={title}>
      <h3 className="px-4 pt-4 pb-1.5 text-xs font-semibold tracking-wide text-dim uppercase sm:px-5">{title}</h3>
      <ul className="border-t border-line">{children}</ul>
    </section>
  )
}

export type Item = [string, string[], boolean?]  // what it is, its paths, whether it is your chats (shown bold)

/** "Goes" in red and "Stays" (the chats first): what an action does to your files. */
export function GoesStays({ goes, stays, goesIcon: GoesIcon }: { goes: Item[]; stays: Item[]; goesIcon: LucideIcon }) {
  const list = (items: Item[]) => (
    <ul className="flex flex-col gap-1.5">
      {items.map(([what, paths, chats]) => (
        <li key={what} className="text-sm">
          <span className={chats ? 'font-semibold' : ''}>{what}</span>
          {paths.map((p) => <span key={p} className="block font-mono text-xs text-dim [overflow-wrap:anywhere]">{p}</span>)}
        </li>
      ))}
    </ul>
  )
  return (
    <div className="flex flex-col gap-2.5">
      {goes.length > 0 && <div className="rounded-lg bg-inset px-3.5 py-2.5">
        <h4 className="mb-1.5 flex items-center gap-1.5 text-sm font-bold text-bad"><GoesIcon size={14} />{t('terminals.research.goes')}</h4>
        {list(goes)}</div>}
      <div className="rounded-lg bg-inset px-3.5 py-2.5">
        <h4 className="mb-1.5 flex items-center gap-1.5 text-sm font-bold"><Shield size={14} />{t('terminals.research.stays')}</h4>
        {list(stays)}</div>
    </div>
  )
}
