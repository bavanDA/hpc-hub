// Property tests for putting long backend messages back together (rpcParts.ts). The promise is in hpc_hub/api/
// server.py send: a line longer than PART goes out as parts {n, i, of, s}, and the window must get the very line
// back, once, whatever else goes out between its parts (2026-11-30, Windows lag report). Fixed seeds: the same
// cases on every run.
import * as fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import { Parts, type Part } from './rpcParts'

/** json.dumps' default (ensure_ascii): every character past ASCII as \uXXXX, so a cut never splits a character. */
const ascii = (s: string) => s.replace(/[\u0080-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`)

const split = (line: string, n: number, size: number): Part[] => {
  const of = Math.ceil(line.length / size)
  return Array.from({ length: of }, (_, i) => ({ n, i, of, s: line.slice(i * size, (i + 1) * size) }))
}

/** A part as it crosses the pipe: its own JSON-RPC line, read back with JSON.parse (rpc.ts receive). */
const wire = (p: Part): Part => JSON.parse(JSON.stringify({ jsonrpc: '2.0', method: 'part', params: p })).params

const message = fc.record({
  id: fc.integer({ min: 1, max: 2 ** 31 }),
  result: fc.jsonValue(),
  text: fc.string({ unit: 'binary', maxLength: 200 }),
})

describe('parts of long messages', () => {
  it('every message comes back as its exact line, once, in any order, mixed with others; nothing is kept', async () => {
    const sent = fc.tuple(fc.array(message, { minLength: 1, maxLength: 4 }), fc.integer({ min: 1, max: 40 }))
      .chain(([messages, size]) => {
        const lines = messages.map((m) => ascii(JSON.stringify(m)))
        const parts = lines.flatMap((line, k) => split(line, k + 1, size))
        return fc.tuple(fc.constant(messages), fc.constant(lines),
          fc.shuffledSubarray(parts, { minLength: parts.length, maxLength: parts.length }))
      })
    await fc.assert(fc.property(sent, ([messages, lines, order]) => {
      const p = new Parts()
      const got = order.map((x) => p.take(wire(x))).filter((x): x is string => x !== null)
      expect([...got].sort()).toEqual([...lines].sort())
      // what was cut is what Python wrote: the same value as the message
      for (const [k, line] of lines.entries()) {
        expect(JSON.parse(line)).toEqual(JSON.parse(JSON.stringify(messages[k])))
      }
      expect(p.waiting).toBe(0)
    }), { seed: 4201, numRuns: 300 })
  })

  it('a message missing any one part never comes back, and the rest of its parts are only kept', async () => {
    await fc.assert(fc.property(fc.string({ minLength: 2, maxLength: 300 }), fc.integer({ min: 1, max: 30 }), fc.nat(),
      (text, size, drop) => {
        const parts = split(ascii(JSON.stringify(text)), 7, size)
        fc.pre(parts.length > 1)
        const missing = drop % parts.length
        const p = new Parts()
        for (const [i, x] of parts.entries()) if (i !== missing) expect(p.take(wire(x))).toBeNull()
        expect(p.waiting).toBe(1)
      }), { seed: 4203, numRuns: 300 })
  })

  it('a part whose place is not in its message (i past of, of 0 or less, NaN) is dropped, kept nowhere', async () => {
    const bad = fc.oneof(
      fc.record({ i: fc.integer({ min: 1, max: 50 }), of: fc.integer({ min: -5, max: 0 }) }),
      fc.integer({ min: 1, max: 50 }).chain((of) => fc.record({
        i: fc.oneof(fc.integer({ min: of, max: of + 50 }), fc.integer({ min: -50, max: -1 })), of: fc.constant(of) })),
      fc.record({ i: fc.constant(Number.NaN), of: fc.integer({ min: 1, max: 5 }) }),
      fc.record({ i: fc.integer({ min: 0, max: 5 }), of: fc.constant(Number.NaN) }),
    )
    await fc.assert(fc.property(bad, fc.string(), ({ i, of }, s) => {
      const p = new Parts()
      expect(p.take({ n: 1, i, of, s })).toBeNull()
      expect(p.waiting).toBe(0)
    }), { seed: 4204, numRuns: 300 })
  })
})
