// Property tests for where an open file is after a move (movedPath.ts, used by store.ts when a file or folder is
// moved in the Code page's tree): "itself, or a file inside a moved folder; null when it didn't move". Past bug
// class: a prefix that isn't a folder (/h/k/src2 is not inside /h/k/src). Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { movedPath } from './movedPath'

const part = fc.stringMatching(/^[\w.@ -]{1,8}$/).filter((p) => p !== '.' && p !== '..')
const abs = fc.array(part, { minLength: 1, maxLength: 5 }).map((ps) => `/${ps.join('/')}`)

describe('moving a file or folder', () => {
  it('a path inside the moved folder goes with it, and moving it back gives the path again', async () => {
    await fc.assert(fc.property(abs, abs, fc.array(part, { maxLength: 4 }), (from, to, inside) => {
      fc.pre(!to.startsWith(`${from}/`) && !from.startsWith(`${to}/`) && from !== to)
      const p = [from, ...inside].join('/')
      const moved = movedPath(p, from, to)
      expect(moved).toBe([to, ...inside].join('/'))
      expect(movedPath(moved!, to, from)).toBe(p)
    }), { seed: 9301, numRuns: 500 })
  })

  it('a path that only starts with the same letters, or is outside, stays where it is', async () => {
    await fc.assert(fc.property(abs, abs, part, fc.array(part, { maxLength: 3 }), (from, to, more, inside) => {
      const sibling = [`${from}${more}`, ...inside].join('/')  // /h/k/src2/...: not in /h/k/src
      expect(movedPath(sibling, from, to)).toBeNull()
      const parentDir = from.slice(0, from.lastIndexOf('/')) || '/'
      if (parentDir !== from) expect(movedPath(parentDir, from, to)).toBeNull()
    }), { seed: 9302, numRuns: 500 })
  })
})
