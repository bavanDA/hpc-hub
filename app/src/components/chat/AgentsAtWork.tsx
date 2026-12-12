// The agents Claude has at work, over the message box: what each does, for how long, and its tokens, as Claude lists
// them under its own box in the terminal (2026-12-11 owner: "in chats we don't show the agents that are working").
import { tn } from '../../i18n'
import type { AgentAtWork } from './model'

export function AgentsAtWork({ agents, phone }: { agents: AgentAtWork[] | undefined; phone?: boolean }) {
  if (!agents?.length) return null
  return (
    <section aria-label={tn('terminals.chat.agents.working', agents.length)}
      className="mb-2 rounded-xl border border-line bg-card px-3 py-2 text-sm">
      <div className="flex items-center gap-2 font-semibold">
        <span className="size-2 shrink-0 animate-pulse rounded-full bg-[var(--color-orange)]" />
        {tn('terminals.chat.agents.working', agents.length)}
      </div>
      <ul className="m-0 mt-1 flex max-h-32 list-none flex-col gap-0.5 overflow-auto p-0 pl-4">
        {agents.map((a, i) => (
          <li key={`${i}-${a.task}`} className="flex min-w-0 items-baseline gap-3">
            <span className="min-w-0 flex-1 truncate" title={a.task || a.kind}>{a.task || a.kind}</span>
            <span className="shrink-0 text-xs text-dim tabular-nums">{[a.time, !phone && a.tokens].filter(Boolean).join(' · ')}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}
