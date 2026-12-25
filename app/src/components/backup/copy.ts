// The backup flow's words, read from the text file (clusters.backup.*) each time they are used, so they follow the
// language; the getters keep the old shape (start.check, risk.headline(n, d)) for the desktop and the phone.
import { t, tn, type TextKey } from '../../i18n'
import type { CopyResult, Purge, Unseen } from '../../types/backup'
import { count, gb, when } from './format'

export const start = {
  get title() { return t('clusters.backup.start.title') },
  intro: (cluster: string, days: number) => t('clusters.backup.start.intro', { cluster, days }),
  noTimer: (cluster: string) => t('clusters.backup.start.noTimer', { cluster }),
  get check() { return t('clusters.backup.start.check') },
  get anyway() { return t('clusters.backup.start.anyway') },
  get hint() { return t('clusters.backup.start.hint') },
  get agent() { return t('clusters.backup.start.agent') },
  get agentHint() { return t('clusters.backup.start.agentHint') },
  last: (when: string) => t('clusters.backup.start.last', { when }),
  get seeLast() { return t('clusters.backup.start.seeLast') },
}

export const scanning = {
  get title() { return t('clusters.backup.scanning.title') },
  get stop() { return t('clusters.backup.scanning.stop') },
  get failed() { return t('clusters.backup.scanning.failed') },
  get again() { return t('clusters.backup.scanning.again') },
}

const BASIS: Record<Purge['basis'], TextKey> = {
  oldest: 'clusters.backup.risk.basis.oldest', created: 'clusters.backup.risk.basis.created',
  mtime: 'clusters.backup.risk.basis.mtime', atime: 'clusters.backup.risk.basis.atime',
}

export const risk = {
  headline: (files: number, horizon: number, partial = false) => files
    ? t(partial ? 'clusters.backup.risk.headlineAtLeast' : 'clusters.backup.risk.headline',
      { count: count(files), days: horizon })
    : partial ? t('clusters.backup.risk.headlinePart') : t('clusters.backup.risk.headlineNothing', { days: horizon }),
  sub: (bytes: number, folders: number, soonest: number | null) => {
    const size = tn('clusters.backup.risk.size', folders, { size: gb(bytes) })
    if (soonest == null) return size
    if (soonest <= 0) return t('clusters.backup.risk.sizeAnyDay', { size })
    return t('clusters.backup.risk.sizeFirst', { size, when: when(soonest) })
  },
  /** The deadline groups, up to and including a day count; the titles are keys, read with t. */
  groups: [[0, 'clusters.backup.risk.groups.anyDay'], [7, 'clusters.backup.risk.groups.week'],
    [14, 'clusters.backup.risk.groups.twoWeeks'], [Infinity, 'clusters.backup.risk.groups.later']] as const,
  basis: (_cluster: string, p: Purge) => t(BASIS[p.basis]),
  full: (pct: number, cluster: string, days: number) => t('clusters.backup.risk.full', { pct, cluster, days }),
  unseen: (why: Unseen) => t(why === 'time' ? 'clusters.backup.risk.partial' : why === 'old'
    ? 'clusters.backup.risk.old' : 'clusters.backup.risk.stopped'),
  unread: (n: number) => tn('clusters.backup.risk.unread', n),
  /** Why the check didn't read a place: the cluster's own words, or summarize.py's OTHER_DISK. */
  whyUnread: (why: string) => why === 'another disk' ? t('clusters.backup.risk.otherDisk') : why,
  get busy() { return t('clusters.backup.risk.busy') },
  get plan() { return t('clusters.backup.risk.plan') },
  get again() { return t('clusters.backup.risk.again') },
  nothing: (partial: boolean, unread: number, horizon: number) =>
    partial ? t('clusters.backup.risk.nothingPart', { days: horizon })
      : t(unread > 0 ? 'clusters.backup.risk.nothingUnread' : 'clusters.backup.risk.nothing'),
}

export const plan = {
  get title() { return t('clusters.backup.plan.title') },
  get keep() { return t('clusters.backup.plan.keep') },
  get leave() { return t('clusters.backup.plan.leave') },
  get whole() { return t('clusters.backup.plan.whole') },
  get wholeHint() { return t('clusters.backup.plan.wholeHint') },
  onlySoon: (days: number) => t('clusters.backup.plan.onlySoon', { days }),
  get onlySoonHint() { return t('clusters.backup.plan.onlySoonHint') },
  /** Who picked a row: Claude, you, or '' for the rules. */
  by: (who: string) => who === 'agent' ? 'Claude' : who === 'you' ? t('clusters.backup.plan.byYou') : '',
  get space() { return t('clusters.backup.plan.space') },
  get empty() { return t('clusters.backup.plan.empty') },
  get leftEmpty() { return t('clusters.backup.plan.leftEmpty') },
}

export const space = {
  get title() { return t('clusters.backup.space.title') },
  uses: (bytes: string, exact: boolean) =>
    t(exact ? 'clusters.backup.space.uses' : 'clusters.backup.space.usesAbout', { size: bytes }),
  after: (after: string, quota: string, pct: number) => t('clusters.backup.space.after', { after, quota, pct }),
  noQuota: (after: string) => t('clusters.backup.space.noQuota', { after }),
  shared: (n: number) => t('clusters.backup.space.shared', { people: n }),
  where: (dest: string) => t('clusters.backup.space.where', { dest }),
  get leaveBiggest() { return t('clusters.backup.space.leaveBiggest') },
  get homeCode() { return t('clusters.backup.space.homeCode') },
  get homeCodeHint() { return t('clusters.backup.space.homeCodeHint') },
  get notBacked() { return t('clusters.backup.space.notBacked') },
  files: (adds: number, limit: number, has: number) =>
    t('clusters.backup.space.files', { adds: count(adds), limit: count(limit), has: count(has) }),
  get tryFirst() { return t('clusters.backup.space.tryFirst') },
  get retry() { return t('clusters.backup.space.retry') },
  get tryHint() { return t('clusters.backup.space.tryHint') },
  get trying() { return t('clusters.backup.space.trying') },
  ready: (files: number, bytes: string) => t('clusters.backup.space.ready', { count: count(files), size: bytes }),
  replaced: (n: number) => n
    ? t('clusters.backup.space.replaced', { count: count(n), folder: '.hpc-hub-replaced' })
    : t('clusters.backup.space.replacedNone'),
  busy: (n: number) => tn('clusters.backup.space.busy', n),
  gone: (n: number) => tn('clusters.backup.space.gone', n),
  unread: (n: number) => tn('clusters.backup.space.unread', n),
  firstTime: (n: number) => tn('clusters.backup.space.firstTime', n),
  copy: (bytes: string) => t('clusters.backup.space.copy', { size: bytes }),
  get back() { return t('clusters.backup.space.back') },
}

export const copying = {
  title: (bytes: string) => t('clusters.backup.copying.title', { size: bytes }),
  job: (_id: string) => t('clusters.backup.copying.job'),
  get stop() { return t('clusters.backup.copying.stop') },
  get stopTitle() { return t('clusters.backup.copying.stopTitle') },
  get stopText() { return t('clusters.backup.copying.stopText') },
  get keep() { return t('clusters.backup.copying.keep') },
  get verifying() { return t('clusters.backup.copying.verifying') },
}

/** The files of a copy that aren't in project: how many of each kind there are, the names that came along, and how many
    names didn't. A job of an older version gives no counts. */
export function missing(r: CopyResult) {
  const kinds = [
    { names: r.busy.map((p) => [p, t('clusters.backup.done.jobWriting')]), count: r.busy_count },
    { names: r.failed.map((x) => [x.path, x.why]), count: r.failed_count },
    { names: (r.differ ?? []).map((p) => [p, t('clusters.backup.done.differs')]), count: r.differ_count },
    { names: (r.gone ?? []).map((p) => [p, t('clusters.backup.done.noLonger')]), count: r.gone_count },
  ]
  const [busy, failed, differ, gone] = kinds.map((k) => Math.max(k.count ?? 0, k.names.length))
  const rows = kinds.flatMap((k) => k.names)
  return { busy, failed, differ, gone, rows, more: busy + failed + differ + gone - rows.length }
}

export const done = {
  title: (files: number) => tn('clusters.backup.done.title', files),
  checked: ({ verified, by_date_count: dated = 0, scratch_empty: empty }: Pick<CopyResult, 'verified' | 'by_date_count' | 'scratch_empty'>) =>
    empty ? t('clusters.backup.done.scratchEmpty')
      : verified !== 'checksum' ? dated ? tn('clusters.backup.done.checkedSizePartly', dated) : t('clusters.backup.done.checkedSize')
        : dated ? tn('clusters.backup.done.checkedPartly', dated) : t('clusters.backup.done.checkedChecksum'),
  some: (files: number) => files ? tn('clusters.backup.done.some', files) : t('clusters.backup.done.none'),
  unread: (n: number) => tn('clusters.backup.done.unread', n),
  get notes() { return t('clusters.backup.done.notes') },
  get open() { return t('clusters.backup.done.open') },
  get weekly() { return t('clusters.backup.done.weekly') },
  partial: (copied: number, total: number) =>
    t('clusters.backup.done.partial', { copied: count(copied), total: count(total) }),
  busy: (n: number) => tn('clusters.backup.done.busy', n),
  failed: (n: number) => tn('clusters.backup.done.failed', n),
  gone: (n: number) => tn('clusters.backup.done.gone', n),
  more: (n: number) => tn('clusters.backup.done.more', n),
  mismatch: (n: number) => tn('clusters.backup.done.mismatch', n),
  mismatchHelp: (help: string) => t('clusters.backup.done.mismatchHelp', { help }),
  get again() { return t('clusters.backup.done.again') },
  get newCheck() { return t('clusters.backup.done.newCheck') },
}

export const reminders = {
  get title() { return t('clusters.backup.reminders.title') },
  get weekly() { return t('clusters.backup.reminders.weekly') },
  get weeklyHint() { return t('clusters.backup.reminders.weeklyHint') },
  get day() { return t('clusters.backup.reminders.day') },
  get time() { return t('clusters.backup.reminders.time') },
  every: (dayName: string, time: string) => t('clusters.backup.reminders.every', { day: dayName, time }),
  horizon: (days: number) => t('clusters.backup.reminders.horizon', { days }),
  next: (when: string) => t('clusters.backup.reminders.next', { when }),
  get save() { return t('clusters.backup.reminders.save') },
}

export const notices = {
  atRisk: (cluster: string) => t('clusters.backup.notices.atRisk', { cluster }),
  get done() { return t('clusters.backup.notices.done') },
  doneText: (files: number) => tn('clusters.backup.notices.doneText', files),
}

export const banner = {
  files: (_files: number, soonest: number) => t('clusters.backup.banner.files', { when: when(soonest) }),
  get see() { return t('clusters.backup.banner.see') },
  usage: (days: number) => t('clusters.backup.banner.usage', { days }),
  get usageLink() { return t('clusters.backup.banner.usageLink') },
}

const DAY_KEYS: TextKey[] = ['clusters.backup.days.monday', 'clusters.backup.days.tuesday',
  'clusters.backup.days.wednesday', 'clusters.backup.days.thursday', 'clusters.backup.days.friday',
  'clusters.backup.days.saturday', 'clusters.backup.days.sunday']

/** The week's days, Monday first; each one is read from the text file when it is used (DAYS[0], DAYS.map). */
export const DAYS: readonly string[] = new Proxy(DAY_KEYS, {
  get: (keys, p) => typeof p === 'string' && /^\d+$/.test(p) ? t(keys[Number(p)]) : Reflect.get(keys, p),
})
