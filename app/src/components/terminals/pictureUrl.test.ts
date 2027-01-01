import { describe, expect, it } from 'vitest'

import { pictureUrl } from './imageData'

describe("a picked picture's address", () => {
  it('keeps a known type and its bytes', () => {
    const url = pictureUrl('image/jpeg', 'ab+/c=')
    expect(url.startsWith('data:image/jpeg;base64,')).toBe(true)
    expect(decodeURIComponent(url.split(',')[1])).toBe('ab+/c=')
  })
  it('takes over no other type', () => {
    for (const bad of ['text/html', 'image/png,<b>', 'image/x"onload="y', '']) expect(pictureUrl(bad, 'AA')).toBe('data:image/png;base64,AA')
  })
})
