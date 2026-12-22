// What has to be said about unsaved text in the storage of this device. ToastProvider shows it.
/** notKept: it can't be kept, for example in a full storage. old: files whose text goes in a week. */
export type DraftNews = { kind: 'notKept' } | { kind: 'old'; files: string[] }
type Show = (news: DraftNews) => () => void  // answers how to take it away

let show: Show | null = null
let over: (() => void) | null = null  // takes "can't be kept" away
export const setDraftNews = (fn: Show | null) => { show = fn }

/** Whether text could be kept. Said once, and taken away when it works again. */
export function noteKept(works: boolean) {
  if (works) {
    over?.()
    over = null
  } else over ??= show?.({ kind: 'notKept' }) ?? null
}

/** False when nobody could be told. */
export function sayOld(files: string[]): boolean {
  show?.({ kind: 'old', files })
  return !!show
}
