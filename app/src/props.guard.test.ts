// fast-check 5's fc.assert returns a Promise ("WARNING: Has to be awaited", its own docs): a property test that
// forgets the await passes whatever the property finds. Every property test awaits each check, and each has a
// fixed seed so CI and every computer run the same cases.
import { describe, expect, it } from 'vitest'

// every test file but this one (a glob never lists the file it is in)
const tests = import.meta.glob(['./**/*.test.{ts,tsx}'], { query: '?raw', import: 'default', eager: true }) as
  Record<string, string>

const usesFastCheck = (text: string) => /from 'fast-check'/.test(text)

/** What is wrong with one property test file: an fc.assert not awaited, one with no seed. */
function problems(file: string, text: string): string[] {
  const bad: string[] = []
  for (const m of text.matchAll(/fc\.assert\(/g)) {
    if (!text.slice(Math.max(0, m.index - 6), m.index).endsWith('await ')) {
      bad.push(`${file}:${text.slice(0, m.index).split('\n').length} no await`)
    }
  }
  const asserts = text.match(/fc\.assert\(/g)?.length ?? 0
  const seeds = text.match(/\{ seed: \d+/g)?.length ?? 0
  if (seeds < asserts) bad.push(`${file}: ${asserts} fc.assert, ${seeds} seeds`)
  if (/fc\.(check|sample|statistics)\(/.test(text)) bad.push(`${file}: fc.check/sample/statistics return Promises too`)
  return bad
}

describe('property tests', () => {
  const files = Object.entries(tests).filter(([, text]) => usesFastCheck(text))

  it('are found (this check looks at something)', () => expect(files.length).toBeGreaterThanOrEqual(8))

  it('await every fc.assert and give it a seed', () => {
    expect(files.flatMap(([file, text]) => problems(file, text))).toEqual([])
  })

  it('the check sees a missing await and a missing seed', () => {
    expect(problems('x', "it('x', async () => { fc.assert(fc.property(fc.nat(), () => true), { seed: 1 }) })"))
      .toEqual(['x:1 no await'])
    expect(problems('x', "it('x', async () => { await fc.assert(fc.property(fc.nat(), () => true)) })"))
      .toEqual(['x: 1 fc.assert, 0 seeds'])
  })
})
