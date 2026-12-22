// What a / command printed over several lines (/context, /cost): its rows and columns kept, as the terminal draws them;
// a row wider than the chat scrolls sideways instead of being broken.
import type { ReactNode } from 'react'

export function Printed({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <pre tabIndex={0} className={`max-w-full shrink-0 overflow-x-auto rounded-xl border border-line bg-card px-3.5 py-2.5 text-left
      font-mono text-xs leading-relaxed whitespace-pre text-dim${className}`}>{children}</pre>
  )
}
