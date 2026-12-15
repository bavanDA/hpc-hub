// A read back from the top of the chat puts what came before above the rows you were reading; the view stays on them.
import { describe, expect, it } from 'vitest'

import { kept, placeOf } from './keepPlace'

/** A made-up list: each row's top and height in the content, the content scrolled by `scroll`. */
function page(rows: { top: number; height: number; note?: boolean }[], scroll: number) {
  const els = rows.map((r) => ({
    r, isConnected: true, dataset: r.note ? { earlier: '' } : {},
    getBoundingClientRect: () => ({ top: r.top - page.scroll, bottom: r.top + r.height - page.scroll }),
  }))
  page.scroll = scroll
  const content = { children: els, getBoundingClientRect: () => ({ top: -page.scroll, bottom: 0 }) }
  const list = { getBoundingClientRect: () => ({ top: 0, bottom: 600 }) }
  return { els, content: content as unknown as HTMLElement, list: list as unknown as HTMLElement }
}
page.scroll = 0

describe('a read back keeps the view on the row you were reading', () => {
  it('moves by what came in above, not by what came in below meanwhile', () => {
    // the list grew by 800: 300 of earlier messages above, and 500 at the end as Claude went on meanwhile. Growing
    // the scroll by all 800 put you 500 past the row you were reading
    const { els, content, list } = page([{ top: 0, height: 20, note: true }, { top: 20, height: 200 }, { top: 220, height: 300 }], 10)
    const place = placeOf(list, content)
    expect(place?.row).toBe(els[1])  // the first row you see, not the note above it
    els[1].r.top += 300; els[2].r.top += 300  // 300 of earlier messages in above
    page.scroll = 4  // and you scrolled a little while it read
    expect(kept(place, content)).toBe(300)
  })

  it('moves nothing once that row is gone, or when there was none', () => {
    const { els, content, list } = page([{ top: 0, height: 20, note: true }, { top: 20, height: 200 }], 0)
    const place = placeOf(list, content)
    els[1].isConnected = false
    expect(kept(place, content)).toBe(0)
    expect(kept(null, content)).toBe(0)
    expect(placeOf(list, page([{ top: 0, height: 20, note: true }], 0).content)).toBeNull()
  })

  it('takes the first row in view, whatever the scroll', () => {
    const { els, content, list } = page([{ top: 0, height: 20, note: true }, { top: 20, height: 100 }, { top: 120, height: 300 }], 150)
    expect(placeOf(list, content)?.row).toBe(els[2])
  })
})
