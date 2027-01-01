// Restart in an agent tab's top bar (2026-12-16 owner: "each chat should have restart button as well"): the agent
// starts again in its own session on its node and goes on with the same chat (tools.agent_restart: each agent's
// resume option). Mostly for an agent that exited or hung. While it replies, it asks first: the reply stops.
// Not offered once the session is over (its node gone, or ended): the tab's own card offers Continue there.
import { RotateCw } from 'lucide-react'
import { useState } from 'react'

import { t } from '../../i18n'
import { ConfirmDialog } from '../e/ConfirmDialog'
import { useToast } from '../useToast'
import { restartAgent, type Where } from './restart'

/** The restart itself, for a button or a menu's line: one press, and the window that asks while the agent replies. */
export function useRestart(tab: Where, who: string) {
  const toast = useToast()
  const [asking, setAsking] = useState(false)
  const [going, setGoing] = useState(false)
  const restart = async (force: boolean) => {
    setGoing(true)
    try {
      const got = await restartAgent(tab, force)
      if (got === 'ask') setAsking(true)
      else if (got !== 'none') toast(t(got === 'done' ? 'terminals.chat.restart.done' : 'terminals.chat.restart.fresh', { who }))
    } catch (e) {
      toast(e instanceof Error ? e.message : String(e))
    } finally {
      setGoing(false)
    }
  }
  const asks = asking && <ConfirmDialog title={t('terminals.chat.restart.confirmTitle', { who })}
    text={t('terminals.chat.restart.confirmText')} keep={t('common.cancel')} confirm={t('terminals.chat.restart.button')}
    onConfirm={() => void restart(true)} onClose={() => setAsking(false)} />
  return { restart: () => void restart(false), going, asks }
}

/** label: its words, where they aren't Restart. */
export function RestartButton({ tab, who, phone = false, label = t('terminals.chat.restart.button') }: { tab: Where; who: string; phone?: boolean
  label?: string }) {
  const { restart, going, asks } = useRestart(tab, who)
  return <>
    <button type="button" disabled={going} onClick={restart} title={t('terminals.chat.restart.tip', { who })}
      className={`flex shrink-0 items-center gap-1.5 rounded-lg border border-line-strong px-2.5 text-sm text-dim
        hover:bg-hover hover:text-text disabled:opacity-60 ${phone ? 'h-9 whitespace-nowrap active:bg-pressed' : 'h-8'}`}>
      <RotateCw size={14} aria-hidden className={going ? 'animate-spin' : ''} /><span className="group-data-narrow/bar:sr-only">{label}</span>
    </button>
    {asks}
  </>
}
