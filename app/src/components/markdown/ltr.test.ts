import { describe, expect, it } from 'vitest'

import { ltrRuns, turns } from './ltr'

const runs = (text: string) => ltrRuns(text).map(([a, b]) => text.slice(a, b))

describe('what is read from the left in a Persian or Arabic text', () => {
  it('a whole command, path or option, with the signs at its ends', () => {
    for (const s of ['./run.sh', '--force', '/home/u/x/', 'rm -rf ./build/', 'ls ~/data/*', 'cat a.txt > /dev/null &', '-rf /',
      '$HOME/', 'echo $(date)', 'cd ..', 'a[0]', 'f(x)', '2026-12-22', '"a b"c', 'k="1"']) {
      expect(runs(`اجرا کن ${s} لطفاً`)).toEqual([s])
      expect(turns(s) || /^[a-z].*[a-z]$/i.test(s)).toBe(true)
    }
  })
  it('not the marks of the sentence, the list or the brackets around it', () => {
    expect(runs('اجرا کن run.sh.')).toEqual(['run.sh'])
    expect(runs('- ./a.sh را')).toEqual(['./a.sh'])
    expect(runs('۱\n2. ./b/ را')).toEqual(['./b/'])
    expect(runs('فایل (./a.sh) را')).toEqual(['./a.sh'])
    expect(runs('فایل (./a.sh را) ببین')).toEqual(['./a.sh'])
    expect(runs('گفت "--force" را')).toEqual(['--force'])
    expect(runs('بله: --x, و --y!')).toEqual(['--x', '--y'])
  })
  it('a word or a number alone is drawn right already', () => {
    expect(['Slurm', 'run the job', '42', '!!'].map(turns)).toEqual([false, false, false, false])
  })
  it('a long line of signs is quick', () => {
    const at = Date.now()
    for (const c of ['(', '"', '!', ' (', 'a!', '- ']) ltrRuns(`س ${c.repeat(100_000)} س`)
    expect(Date.now() - at).toBeLessThan(1000)
  })
})
