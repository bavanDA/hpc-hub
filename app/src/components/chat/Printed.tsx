// What a / command printed over several lines (/context, /cost): its rows and columns kept, as the terminal draws them;
// a row wider than the chat scrolls sideways instead of being broken. Sentences without columns wrap.
import type { ReactNode } from 'react'

const SPACED = /\S {2,}\S|\S\t+\S|[│┃┼├]|\|.*\|/

/** Do its rows line up with each other: two of them or more with wide gaps or bars in them? */
export const inColumns = (text: string) => text.split('\n').filter((row) => SPACED.test(row)).length > 1

export function Printed({ children, text, className = '' }: { children: ReactNode; text: string; className?: string }) {
  return (
    <pre tabIndex={0} className={`max-w-full shrink-0 overflow-x-auto rounded-xl border border-line bg-card px-3.5 py-2.5 text-left
      font-mono text-xs leading-relaxed text-dim ${inColumns(text) ? 'whitespace-pre' : 'whitespace-pre-wrap [overflow-wrap:anywhere]'}${className}`}>{children}</pre>
  )
}
