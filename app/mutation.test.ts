// The mutation job's Vitest config (.github/ci/mutation/vitest.config.mjs): a test that reads a source file's text
// (?raw) gets the file as it was checked out, not with Stryker's mutants written into it. Only files in app/src.
// And its shards (shard.mjs): every mutant is tested by exactly one of the jobs.
import { join, resolve } from 'node:path'

import { afterEach, describe, expect, it, vi } from 'vitest'

import { asCheckedOut } from '../.github/ci/mutation/as-checked-out.mts'
import { parseShard, shardOf, strykerPlugins } from '../.github/ci/mutation/shard.mjs'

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

describe('the shards', () => {
  // places as Stryker's checkers get them: from 0
  const mutant = (id: string, file: string, mutatorName: string, [l1, c1, l2, c2]: number[]) => {
    const location = { start: { line: l1 - 1, column: c1 - 1 }, end: { line: l2 - 1, column: c2 - 1 } }
    return { id, file, fileName: resolve(file), mutatorName, location }
  }
  const mutants = [
    mutant('0', 'src/a.ts', 'StringLiteral', [1, 1, 1, 5]),
    mutant('1', 'src/a.ts', 'BlockStatement', [3, 10, 9, 2]),
    mutant('2', 'src/components/x/View.tsx', 'EqualityOperator', [12, 7, 12, 20]),
  ]
  const checker = async (shard: string) => {
    vi.stubEnv('SHARD', shard)
    const made = new strykerPlugins[0].injectableClass()
    await made.init()
    return made
  }
  afterEach(() => vi.unstubAllEnvs())

  it('are the ones mutation.py works out for the summary', () => {
    // the same numbers as in tests/test_workflow_mutation.py
    expect(mutants.map((m) => shardOf(m, 8))).toEqual([6, 7, 4])
  })

  it('test each mutant once, and say whose the others are', async () => {
    const answers = []
    for (let k = 0; k < 8; k++) answers.push(await (await checker(`${k}/8`)).check(mutants))
    for (const m of mutants) {
      const shard = shardOf(m, 8)
      answers.forEach((all, k) =>
        expect(all[m.id]).toEqual(
          k === shard ? { status: 'passed' } : { status: 'compileError', reason: `shard ${shard}` },
        ),
      )
    }
    const alone = await checker('0/1')
    expect(Object.values(await alone.check(mutants)).map((a) => a.status)).toEqual(['passed', 'passed', 'passed'])
    expect(alone.group(mutants)).toEqual([['0', '1', '2']])
  })

  it('stop Stryker when $SHARD is not one', async () => {
    expect(parseShard('7/8')).toEqual([7, 8])
    for (const said of [undefined, '', '8/8', '-1/8', '0/0', '1', ' 0/8', '0/8/1']) {
      expect(() => parseShard(said), String(said)).toThrow('SHARD must be')
    }
    await expect(checker('8/8')).rejects.toThrow('SHARD must be')
  })
})
