// What has to be said about unsaved text in the storage of this device. ToastProvider shows it.
/** notKept: it can't be kept, for example in a full storage. old: files whose text goes in a week or more. */
export type DraftNews = { kind: 'notKept' } | { kind: 'old'; files: string[] }
/** Answers how to change what is said, or to take it away. Neither brings back what was closed. */
type Show = (news: DraftNews) => (next?: DraftNews) => void

let show: Show | null = null
let over: (() => void) | null = null  // takes "can't be kept" away
let old: ReturnType<Show> | null = null
export const setDraftNews = (fn: Show | null) => { show = fn }

/** Whether text could be kept. Said once, and taken away when it works again. */
export function noteKept(works: boolean) {
  if (works) {
    over?.()
    over = null
  } else over ??= show?.({ kind: 'notKept' }) ?? null
}

/** The files with old text; none takes the message away. False when nobody could be told. */
export function sayOld(files: string[]): boolean {
  const news = files.length ? { kind: 'old' as const, files } : undefined
  if (old) old(news)
  else if (news) old = show?.(news) ?? null
  if (!news) old = null
  return !!show
}
