// A read back from the top of the chat puts what came before above the rows you were reading. The view stays on
// them: it moves by as much as the row at the top of the view moved, never by what came in below meanwhile (Claude
// going on while the read was on its way), which growing the scroll by the list's whole growth did.

/** The row at the top of the view as a read back began, and where it stood in the content. */
export type Place = { row: Element; top: number }

const topIn = (row: Element, content: Element) => row.getBoundingClientRect().top - content.getBoundingClientRect().top

/** The first row in view, past the note on earlier messages (data-earlier), which stays at the top. */
export function placeOf(list: Element, content: Element): Place | null {
  const view = list.getBoundingClientRect().top
  for (const row of Array.from(content.children)) {
    if ('earlier' in (row as HTMLElement).dataset) continue
    if (row.getBoundingClientRect().bottom > view) return { row, top: topIn(row, content) }
  }
  return null
}

/** How far to scroll so that row stands where it stood: 0 once it is gone, or when there was none. */
export const kept = (p: Place | null, content: Element) => p && p.row.isConnected ? topIn(p.row, content) - p.top : 0
