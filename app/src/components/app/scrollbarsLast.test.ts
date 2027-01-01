import { expect, it } from 'vitest'

import { installScrollbarsLast } from './scrollbarsLast'

// 2026-12-28 and 2027-01-01: the list's scrollbar ran through the session menu in the Linux app
const AGENTS = {
  linuxApp: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15',
  chrome: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36',
  firefox: 'Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0',
  android: 'Mozilla/5.0 (Linux; Android 16; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/144.0.0.0 Mobile Safari/537.36',
  mac: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)',
  windows: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 Edg/144.0.0.0',
}

it('marks the page in the Linux app only', () => {
  const marked = Object.entries(AGENTS).filter(([, agent]) => {
    const root = { dataset: {} as Record<string, string | undefined> }
    installScrollbarsLast(root, agent)
    return 'scrollbarsLast' in root.dataset
  })
  expect(marked.map(([name]) => name)).toEqual(['linuxApp'])
})
