// Property tests for the Jobs list's helpers (format.ts, shownColumns.ts). Promises: format.ts's doc comments ("3 h 41
// min" for Slurm's "3:41:10", "1 d 2 h" for "1-02:00:00", "12 min" for "12:30"; "16 GB" for "16G"), the forms Slurm
// writes a job's time in (squeue(1) %M: days-hours:minutes:seconds, shorter while under a day or an hour; sacct(1)
// Elapsed: [DD-]HH:MM:SS), and shownColumns.ts ("none when nothing is remembered or the storage is blocked"; past bug
// json-not-object-pages, feature-test-plan.md A7/A20: a damaged saved file never breaks the page). Fixed seeds.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import type { Job } from '../../types/jobs'
import { filterJobs, memText, ranFor, sortJobs, type SortKey } from './format'
import { ALWAYS, hiddenColumns, KEY, rememberHidden, toggled } from './shownColumns'

const two = (n: number) => String(n).padStart(2, '0')
/** squeue's %M for a job that ran this long. */
function squeueTime(s: number): string {
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
  if (d) return `${d}-${two(h)}:${two(m)}:${two(x)}`
  return h ? `${h}:${two(m)}:${two(x)}` : `${m}:${two(x)}`
}
/** sacct's Elapsed: always hours, and days when there are any. */
function sacctTime(s: number): string {
  const d = Math.floor(s / 86400), rest = s % 86400
  const hms = `${two(Math.floor(rest / 3600))}:${two(Math.floor((rest % 3600) / 60))}:${two(rest % 60)}`
  return d ? `${d}-${hms}` : hms
}

describe('how long a job ran', () => {
  it('reads both of Slurm\'s forms the same, in the largest two units, minutes never under 1', async () => {
    await fc.assert(fc.property(fc.oneof(fc.integer({ min: 0, max: 400 * 86400 }), fc.integer({ min: 0, max: 7200 })),
      (s) => {
        const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60)
        const want = d ? (h ? `${d} d ${h} h` : `${d} d`) : h ? (m ? `${h} h ${m} min` : `${h} h`) : `${m || 1} min`
        expect(ranFor(squeueTime(s))).toBe(want)
        expect(ranFor(sacctTime(s))).toBe(want)
      }), { seed: 9101, numRuns: 1000 })
  })
})

describe('memory', () => {
  it('"<n><K|M|G|T>" in either case reads "<n> <unit>B"; anything else is left as Slurm wrote it', async () => {
    const number = fc.oneof(fc.nat({ max: 10 ** 6 }).map(String),
      fc.tuple(fc.nat({ max: 999 }), fc.nat({ max: 99 })).map(([a, b]) => `${a}.${b}`))
    await fc.assert(fc.property(number, fc.constantFrom(...'KMGTkmgt'), fc.string({ maxLength: 8 }), (n, u, other) => {
      expect(memText(`${n}${u}`)).toBe(`${n} ${u.toUpperCase()}B`)
      if (!/^\d+(\.\d+)?[KMGT]$/i.test(other)) expect(memText(other)).toBe(other)
    }), { seed: 9102, numRuns: 500 })
  })
})

const job = (id: number, over: Partial<Job>): Job => ({
  job_id: String(id), name: 'train', user: 'jdoe', partition: 'general', state: 'RUNNING', elapsed: '1:00', limit: '',
  cpus: '1', mem: '', where: '', qos: '', billing: 0, factor: 1, gpu: '', from_app: false, su_spent: 0, su_max: 0,
  su: '', seconds: 0, limit_seconds: 0, elapsed_text: '', limit_text: '', reason: '', qos_shown: '', cancellable: true,
  ...over,
})
const word = fc.stringMatching(/^[A-Za-z0-9_-]{0,8}$/)
const jobs = fc.uniqueArray(fc.integer({ min: 1, max: 10 ** 7 }), { maxLength: 25 }).chain((ids) =>
  fc.tuple(...ids.map((id) => fc.record({
    name: word, user: word, partition: word, qos: word, reason: word, where: word, seconds: fc.nat({ max: 10 ** 6 }),
    cpus: fc.nat({ max: 512 }).map(String), su_spent: fc.nat({ max: 10 ** 4 }),
    state: fc.constantFrom('RUNNING', 'PENDING', 'COMPLETING', 'CONFIGURING', 'SUSPENDED'),
    estimated_start: fc.constantFrom('', '2026-12-22T21:00:00-05:00', '2026-12-22T20:30:00-06:00', '2027-01-02T08:00:00-05:00'),
  }).map((over) => job(id, over)))))
const KEYS: SortKey[] = ['id', 'name', 'user', 'queue', 'state', 'time', 'res', 'su', 'where']

describe('sorting and finding jobs', () => {
  it('a sort keeps every job, and sorting the other way is the same list backwards, jobs without a start time last', async () => {
    await fc.assert(fc.property(jobs, fc.constantFrom(...KEYS), (list, key) => {
      const up = sortJobs(list, key, false), down = sortJobs(list, key, true)
      expect(up.map((j) => j.job_id).sort()).toEqual(list.map((j) => j.job_id).sort())
      // by start time, waiting jobs without an estimate stay last both ways; each part is the other backwards
      const last = (j: Job) => key === 'where' && j.state === 'PENDING' && !j.estimated_start
      const ids = (l: Job[]) => l.map((j) => j.job_id)
      expect(ids(down)).toEqual([...ids(up.filter((j) => !last(j))).reverse(), ...ids(up.filter(last)).reverse()])
      expect(ids(up)).toEqual([...ids(up.filter((j) => !last(j))), ...ids(up.filter(last))])
    }), { seed: 9103, numRuns: 500 })
  })

  it('finding keeps the list\'s order and exactly the jobs in the state whose fields hold the words, in any case',
    async () => {
      await fc.assert(fc.property(jobs, fc.constantFrom('', 'RUNNING', 'PENDING'), word, fc.boolean(),
        (list, state, q, upper) => {
          const typed = ` ${upper ? q.toUpperCase() : q.toLowerCase()} `
          const holds = (j: Job) => [j.job_id, j.name, j.user, j.partition, j.reason]
            .some((v) => v.toLowerCase().includes(q.toLowerCase()))
          expect(filterJobs(list, state, typed)).toEqual(list.filter((j) => (!state || j.state === state) && holds(j)))
        }), { seed: 9104, numRuns: 500 })
    })
})

const COLUMNS: SortKey[] = KEYS
const store = (raw: string | null) => {
  const kept = new Map<string, string>(raw === null ? [] : [[KEY, raw]])
  return { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v) }
}

describe('hidden columns', () => {
  it('what is remembered comes back, and showing or hiding a column twice changes nothing; Name always shows',
    async () => {
      await fc.assert(fc.property(fc.subarray(COLUMNS), fc.array(fc.constantFrom(...COLUMNS), { maxLength: 6 }),
        (hidden, clicks) => {
          const s = store(null)
          let set = new Set(hidden.filter((k) => k !== ALWAYS))
          for (const k of clicks) set = toggled(set, k)
          expect(set.has(ALWAYS)).toBe(false)
          for (const k of COLUMNS) {
            expect(toggled(toggled(set, k), k)).toEqual(set)
            expect(toggled(set, k).has(k)).toBe(k === ALWAYS ? false : !set.has(k))
          }
          rememberHidden(set, s)
          expect(hiddenColumns(COLUMNS, s)).toEqual(set)
        }), { seed: 9105, numRuns: 500 })
    })

  it('a saved value that is damaged, not a list, or from another version never throws and hides only known columns',
    async () => {
      const saved = fc.oneof(fc.string(), fc.json(), fc.constant('null'), fc.constant('{"0":"id"}'),
        fc.array(fc.oneof(fc.constantFrom(...COLUMNS), fc.string(), fc.integer())).map((a) => JSON.stringify(a)))
      await fc.assert(fc.property(saved, (raw) => {
        const got = hiddenColumns(COLUMNS, store(raw))
        for (const k of got) expect(COLUMNS.includes(k) && k !== ALWAYS).toBe(true)
      }), { seed: 9106, numRuns: 500 })
      const blocked = {
        getItem: () => { throw new Error('SecurityError') }, setItem: () => { throw new Error('quota') },
      }
      expect(hiddenColumns(COLUMNS, blocked)).toEqual(new Set())
      expect(() => rememberHidden(new Set(['id']), blocked)).not.toThrow()
    })
})
