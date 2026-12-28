// The typescript job's mutants are split between jobs, as the python job's are: $SHARD is "<k>/<n>". This Stryker
// checker lets the shard's own mutants through to the tests and answers for each other one that another shard tests
// it, so every shard's report lists every mutant. Which shard has a mutant depends only on what the mutant is (its
// file, kind and place), not on Stryker's numbers or order, which may differ between jobs. mutation.py's ts_shard()
// works out the same for each mutant of the report, and its summary fails when the two disagree.
import { createHash } from 'node:crypto'
import { relative, sep } from 'node:path'

/** Which of COUNT shards tests the mutant. FILE is relative to app/, with /; lines and columns count from 0. */
export function shardOf({ file, mutatorName, location: { start, end } }, count) {
  // from 1, as the report has them
  const place = [start.line, start.column, end.line, end.column].map((n) => n + 1)
  const key = [file, mutatorName, ...place].join(':')
  return Number.parseInt(createHash('sha256').update(key).digest('hex').slice(0, 8), 16) % count
}

/** "<k>/<n>" as [k, n]. Anything else stops Stryker: a shard read wrongly could leave mutants to no job. */
export function parseShard(said) {
  const m = /^(\d+)\/(\d+)$/.exec(said ?? '')
  if (!m || Number(m[1]) >= Number(m[2])) throw new Error(`SHARD must be <k>/<n> with k < n, not ${said}`)
  return [Number(m[1]), Number(m[2])]
}

class ShardChecker {
  async init() {
    this.part = parseShard(process.env.SHARD)
  }

  group(mutants) {
    return [mutants.map(({ id }) => id)] // all at once: there is nothing to build
  }

  async check(mutants) {
    const [mine, count] = this.part
    return Object.fromEntries(
      mutants.map((mutant) => {
        const file = relative(process.cwd(), mutant.fileName).split(sep).join('/')
        const shard = shardOf({ ...mutant, file }, count)
        // Stryker has no word for "another job's": a checker can only pass a mutant or call it a compile error
        return [mutant.id, shard === mine ? { status: 'passed' } : { status: 'compileError', reason: `shard ${shard}` }]
      }),
    )
  }
}

export const strykerPlugins = [{ kind: 'Checker', name: 'shard', injectableClass: ShardChecker }]
