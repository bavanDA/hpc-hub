// The Turbo window's rows (multirun.picker): their order, the queue, account and QoS picked on each, the one cluster
// with the agent, and what goes back to the backend (multirun.save_picks). No React here, so the rules are tested on their own.
import type { Pick, PickAccount, PickRow } from '../../types/multirun'

const ranked = (rows: PickRow[]): PickRow[] => rows.map((r, i) => (r.rank === i + 1 ? r : { ...r, rank: i + 1 }))

/** Row i one place up (by -1) or down (by 1); ranks follow the order. */
export function moved(rows: PickRow[], i: number, by: -1 | 1): PickRow[] {
  const j = i + by
  if (i < 0 || j < 0 || i >= rows.length || j >= rows.length) return rows
  const out = [...rows]
  ;[out[i], out[j]] = [out[j], out[i]]
  return ranked(out)
}

export const accountOf = (r: PickRow): PickAccount | undefined => r.accounts.find((a) => a.name === r.account)

/** The QoS the account may use on the queue. */
export const qosChoices = (r: PickRow): string[] => accountOf(r)?.qos[r.partition] ?? []

/** The QoS picked, where the account and the queue still take it, else their own default. */
function qosFor(r: PickRow): PickRow {
  const a = accountOf(r)
  if (!a || a.qos[r.partition]?.includes(r.qos)) return r
  return { ...r, qos: a.default_qos[r.partition] ?? '' }
}

export const withAccount = (r: PickRow, name: string): PickRow => qosFor({ ...r, account: name })
export const withQueue = (r: PickRow, name: string): PickRow => qosFor({ ...r, partition: name })

/** The biggest job the picked queue takes with the picked priority: [cores, GB]. */
export function biggest(r: PickRow): [number | null, number | null] {
  const sizes = r.queues.find((q) => q.name === r.partition)?.sizes
  return sizes?.[r.qos] ?? sizes?.[''] ?? [null, null]
}

const used = (r: PickRow): boolean => r.use || r.here

/** The cluster with the agent: where it was put, while that cluster is used, else the chat's own. */
export const agentRow = (rows: PickRow[]): PickRow | undefined =>
  rows.find((r) => r.agent && used(r)) ?? rows.find((r) => r.here) ?? rows.find(used)

/** The agent on one cluster, and on no other. */
export const withAgent = (rows: PickRow[], id: string, agent: PickRow['agent']): PickRow[] =>
  rows.map((r) => ({ ...r, agent: r.id === id ? agent : '' }))

/** The picker read again (a cluster connected meanwhile): what you changed stays, what Slurm says comes in. Your
 * order stays; a cluster new to the list goes last. */
export function merged(old: PickRow[], fresh: PickRow[]): PickRow[] {
  const by = new Map(fresh.map((r) => [r.id, r]))
  const out: PickRow[] = []
  for (const o of old) {
    const f = by.get(o.id)
    if (!f) continue
    by.delete(o.id)
    const filled = !o.account && !!f.account  // its account wasn't known before: the backend's pick comes in
    out.push(filled ? { ...f, use: o.use, folder: o.folder, agent: o.agent, rank: o.rank, jobs: o.jobs }
      : qosFor({ ...f, use: o.use, folder: o.folder, agent: o.agent, rank: o.rank, su_cap: o.su_cap, jobs: o.jobs, account: o.account,
        partition: o.partition || f.partition, qos: o.qos || f.qos }))
  }
  return ranked([...out, ...[...by.values()].map((r) => ({ ...r, agent: '' as const }))])
}

/** Every ticked cluster has Jobs here off: no job could go anywhere. */
export function noJobsAnywhere(rows: PickRow[]): boolean {
  const on = rows.filter(used)
  return on.length > 0 && on.every((r) => r.jobs === false)
}

/** The ticked clusters, in their order, as multirun.save_picks takes them. */
export function picked(rows: PickRow[]): Pick[] {
  const at = agentRow(rows)
  return rows.filter(used).map((r, i) => ({ id: r.id, rank: i + 1, folder: r.folder.trim(), partition: r.partition,
    account: r.account, qos: r.qos, agent: r === at ? r.agent || 'claude' : '', su_cap: r.su_cap ?? null,
    jobs: r.jobs !== false }))
}

/** An SU cap as typed: '' is no cap (null), whole SU with or without thousands commas ("1,500") is that number;
 *  decimals, a minus, units or any other text: 'bad'. */
export function parseCap(text: string): number | null | 'bad' {
  const s = text.trim()
  if (!s) return null
  if (!/^(\d+|\d{1,3}(,\d{3})+)$/.test(s)) return 'bad'
  const v = Number(s.replaceAll(',', ''))
  return Number.isSafeInteger(v) ? v : 'bad'
}

/** A cap as the input shows it: "1,500", '' for none. */
export const capText = (cap: number | null): string => (cap === null ? '' : cap.toLocaleString('en-US'))

/** Turbo / "Run on several clusters" only applies when the user has more than one cluster. */
export const hasSeveralClusters = (
  clusters: { kind?: 'cluster' | 'server'; slurm?: boolean }[] | null | undefined,
): boolean => (clusters?.filter((c) => c.kind !== 'server' || c.slurm).length ?? 0) > 1
