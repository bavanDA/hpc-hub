// What "Bring back" in the Get a node window lists and starts with (the owner's mockup, with his answers of
// 2026-12-02): every session that died with your last node, each ticked; a session that finished by itself is not
// listed. Nothing unticked is remembered. Agents resume their chat and get a message, "continue" unless you change
// it; shells open again in their folder.
import type { Profile } from '../../../types/clusters'
import { minutes, slurmTime } from '../../clusters/time'
import type { DeadJob, KeptTab, Workspace } from './types'

export type Draft = {
  ids: string[]  // in the order of the tabs
  picks: Record<string, boolean>
  messages: Record<string, string>
}

export const CONTINUE = 'continue'

/** The agent of a chat HPC Hub can resume, '' for a shell. */
export function chatOf(session: string): 'claude' | 'codex' | 'agy' | 'cursor' | '' {
  const m = /^hpchub-(claude|codex|agy|cursor)-/.exec(session)
  return m ? (m[1] as 'claude' | 'codex' | 'agy' | 'cursor') : ''
}

/** Whether HPC Hub can bring the session back: a Claude or ChatGPT chat, or a shell (not VS Code, Ask all, or an
 *  agent whose chat it can't find), as workspace.py can_bring_back. */
export const canBringBack = (session: string) => !!chatOf(session) || !/^hpchub-/.test(session)
  || session.startsWith('hpchub-term-')

/** also: the tab whose Continue or Open again opened the window, listed even when it isn't one that died with the
 *  last node (an older one, or one that ended by itself). */
export function startDraft(w: Workspace, also = ''): Draft {
  const want = new Set([...w.offered, ...(also ? [also] : [])])
  const ids = w.tabs.filter((x) => want.has(x.session) && (x.state === 'gone' || x.session === also))
    .map((x) => x.session)
  return {
    ids,
    picks: Object.fromEntries(ids.map((id) => [id, true])),
    messages: Object.fromEntries(ids.filter(chatOf).map((id) => [id, CONTINUE])),
  }
}

/** A draft for the workspace as it reads now: the ticks and messages you changed are kept for the ids still there,
 *  new ones come in ticked. */
export function updateDraft(d: Draft, w: Workspace, also = ''): Draft {
  const fresh = startDraft(w, also)
  return {
    ids: fresh.ids,
    picks: Object.fromEntries(fresh.ids.map((id) => [id, d.picks[id] ?? true])),
    messages: Object.fromEntries(fresh.ids.filter(chatOf).map((id) => [id, d.messages[id] ?? CONTINUE])),
  }
}

/** The ticked sessions with their message ('' for a shell). */
export function chosen(d: Draft): { session: string; message: string }[] {
  return d.ids.filter((id) => d.picks[id]).map((id) => ({ session: id, message: chatOf(id) ? d.messages[id] ?? '' : '' }))
}

/** The node and job the offered sessions ran on, and when it ended (seconds; 0 unknown). */
export function lastNode(w: Workspace): { node: string; job: string; end: number; state: string } {
  const first = w.tabs.find((x) => w.offered.includes(x.session))
  const job = w.last || first?.job || ''
  const info = w.jobs[job] ?? {}
  return { node: info.node || first?.node || '', job, end: info.end || first?.ended || 0, state: info.state ?? '' }
}

/** The job a tab ran in, as sacct told it. */
export const jobOf = (w: Workspace | undefined, k: KeptTab | undefined): DeadJob =>
  (k && w?.jobs[k.job]) || {}

/** The ended job's size on top of the saved one: cores, memory, time, GPUs and its queue. The account and the
 *  priority stay yours: one is never picked for you (a course's priority above all). */
export function endedSize(job: DeadJob, base: Profile): Profile {
  const mins = job.time ? minutes(job.time) : null
  return {
    ...base,
    cpus: job.cpus || base.cpus,
    mem_gb: job.mem_gb || base.mem_gb,
    time: mins ? slurmTime(mins) : base.time,
    gpus: job.gpus ?? base.gpus ?? 0,
    gpu_type: job.gpus ? job.gpu_type ?? '' : base.gpu_type ?? '',
    partition: job.partition || base.partition,
  }
}

/** Whether the window's size is not the ended job's (then it offers "Use that size"). */
export function sizeDiffers(p: Profile, job: DeadJob): boolean {
  if (!job.cpus && !job.mem_gb && !job.time) return false
  const mins = job.time ? minutes(job.time) : null
  return (!!job.cpus && p.cpus !== job.cpus) || (!!job.mem_gb && p.mem_gb !== job.mem_gb)
    || (mins !== null && minutes(p.time) !== mins) || (p.gpus ?? 0) !== (job.gpus ?? 0)
}
