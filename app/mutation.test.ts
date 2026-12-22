// The mutation job's Vitest config (.github/ci/mutation/vitest.config.mjs): a test that reads a source file's text
// (?raw) gets the file as it was checked out, not with Stryker's mutants written into it. Only files in app/src.
import { join, resolve } from 'node:path'

import { describe, expect, it } from 'vitest'

import { asCheckedOut } from '../.github/ci/mutation/as-checked-out.mts'

const src = resolve('work', 'app', 'src')
const copy = resolve('runner', 'app-src')
const asked = (file: string, query = '?raw') => asCheckedOut(file + query, copy, src)

describe('asCheckedOut', () => {
  it('gives the copy of a file in src', () => {
    expect(asked(join(src, 'rpc.ts'))).toBe(join(copy, 'rpc.ts'))
    expect(asked(join(src, 'components', 'x', 'View.tsx'))).toBe(join(copy, 'components', 'x', 'View.tsx'))
    expect(asked(join(src, '..data', 'a.ts'))).toBe(join(copy, '..data', 'a.ts')) // a name, not a way out
  })

  it('leaves files outside src alone', () => {
    expect(asked(resolve('work', 'app', 'package.json'))).toBe('')
    expect(asked(resolve('work', 'hpc_hub', 'locales', 'en.json'))).toBe('')
    expect(asked(join(src, '..', 'vite.config.ts'))).toBe('')
    expect(asked(src)).toBe('')
  })

  it('leaves a sibling folder with the same prefix alone', () => {
    expect(asked(resolve('work', 'app', 'src-old', 'rpc.ts'))).toBe('')
    expect(asked(resolve('work', 'app', 'src2', 'rpc.ts'))).toBe('')
  })

  it('takes raw among other query parts, and no other query', () => {
    const file = join(src, 'rpc.ts')
    for (const query of ['?raw', '?import&raw', '?raw&v=1', '?v=1&raw&import', '?raw=']) {
      expect(asked(file, query), query).toBe(join(copy, 'rpc.ts'))
    }
    for (const query of ['', '?', '?url', '?rawish', '?draw', '?v=raw', '?import&rawer']) {
      expect(asked(file, query), query).toBe('')
    }
  })
})
