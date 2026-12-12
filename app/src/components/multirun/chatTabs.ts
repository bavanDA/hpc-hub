// The backend reads a cluster's hpchub mailbox every 3 s while a Claude or ChatGPT chat is open on it, else every
// 30 s (hpc_hub/multirun/mailbox.py): the open chat tabs tell it which clusters (terminals/tabs.ts).
import { chatAgent } from '../terminals/continueChat'

type ChatTab = { cluster: string; session: string; ended: boolean; out?: string }

/** The clusters with a Claude or ChatGPT chat still running in a tab, each once, sorted. out: it runs in
 * a window of its own (terminals/window/), its tab here only let go of it. */
export function chatClusters(tabs: ChatTab[]): string[] {
  return [...new Set(tabs.filter((x) => (!x.ended || x.out) && chatAgent(x.session)).map((x) => x.cluster))].sort()
}

/** Called on every tab change; sends the clusters only when they changed. */
export function chatTeller(send: (clusters: string[]) => void) {
  let told = ''
  return (tabs: ChatTab[]) => {
    const now = chatClusters(tabs)
    if (now.join(' ') === told) return
    told = now.join(' ')
    send(now)
  }
}
