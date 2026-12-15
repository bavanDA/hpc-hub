// The agents Claude has at work, over the message box: what each does, for how long, and its tokens, as Claude lists
// them under its own box in the terminal (2026-12-11 owner: "in chats we don't show the agents that are working").
import { Bot } from 'lucide-react'

import { tn } from '../../i18n'
import type { AgentAtWork } from './model'

export function AgentsAtWork({ agents, phone }: { agents: AgentAtWork[] | undefined; phone?: boolean }) {
  if (!agents?.length) return null
  return (
    <section aria-label={tn('terminals.chat.agents.working', agents.length)}
      className="chat-in tool-running mb-2 overflow-hidden rounded-xl border border-line bg-card px-3.5 py-2.5 text-sm shadow-[0_1px_2px_rgb(0_0_0/0.04)]">
      <div className="flex items-center gap-2 font-semibold">
        <span className="dot-pulse size-2 shrink-0 rounded-full bg-[var(--color-orange)] text-[var(--color-orange)]" />
        <Bot size={14} className="shrink-0 text-dim" aria-hidden />
        <span className="chat-shimmer">{tn('terminals.chat.agents.working', agents.length)}</span>
      </div>
      <ul className="m-0 mt-1.5 flex max-h-36 list-none flex-col gap-1 overflow-auto p-0">
        {agents.map((a, i) => (
          <li key={`${i}-${a.task}`} className="flex min-w-0 items-center gap-2 rounded-lg bg-inset/60 px-2.5 py-1">
            <span className="size-1.5 shrink-0 animate-pulse rounded-full bg-[var(--color-orange)]"
              style={{ animationDelay: `${i * 180}ms` }} />
            <span className="min-w-0 flex-1 truncate" title={a.task || a.kind}>{a.task || a.kind}</span>
            <span className="shrink-0 rounded-md bg-pill px-1.5 py-0.5 text-xs text-dim tabular-nums">
              {[a.time, !phone && a.tokens].filter(Boolean).join(' · ')}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}
