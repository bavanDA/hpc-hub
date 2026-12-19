// Property tests for the app's text (i18n.tsx). The promises are in its header: "{name} in the text is filled in",
// tn "picks by n", and a backend Text (hpc_hub/core/text.py wire: {"$t", "v", "n", "en"}) reads as the app's own
// t()/tn() would, with its English when the app doesn't know the key. Past bug text-self-reference-hang
// (feature-test-plan.md A20): filling a value in must never fill again inside it. Fixed seeds.
import * as fc from 'fast-check'
import { afterEach, describe, expect, it } from 'vitest'

import { en, fromWire, setLanguage, t, tn, type CountKey, type TextKey } from './i18n'

afterEach(() => setLanguage('en', en))

// slot names as en.json has them, mostly from a few so a text and its values share some; never a name every object
// has ("constructor"), which no text uses
const name = fc.oneof(fc.constantFrom('a', 'n', 'name', 'path', 'what'),
  fc.stringMatching(/^[a-z][a-zA-Z0-9]{0,7}$/).filter((n) => !(n in {})))
const literal = fc.string({ maxLength: 12 }).filter((s) => !/[{}]/.test(s))
const textOf = (ps: Piece[]) => ps.map((p) => ('slot' in p ? `{${p.slot}}` : p.text)).join('')
type Piece = { slot: string } | { text: string }
const pieces = fc.array(fc.oneof(name.map((slot): Piece => ({ slot })), literal.map((text): Piece => ({ text }))),
  { maxLength: 8 }).filter((ps) => textOf(ps) !== '')  // en.json has no empty text
// a value may hold anything, braces and replace() patterns ($&, $1) too
const value = fc.oneof(fc.string({ maxLength: 12 }), fc.constantFrom('{a}', '{n}', '$&', '$1', "$'"),
  fc.integer())


describe('filling slots', () => {
  it('each {name} with a value becomes that value, once; a slot with no value stays as it is', async () => {
    await fc.assert(fc.property(pieces, fc.dictionary(name, value, { maxKeys: 6 }), (ps, vars) => {
      setLanguage('en', { prop: { text: textOf(ps) } })
      const want = ps.map((p) => ('slot' in p ? (p.slot in vars ? String(vars[p.slot]) : `{${p.slot}}`) : p.text))
      expect(t('prop.text' as TextKey, vars)).toBe(want.join(''))
    }), { seed: 5101, numRuns: 400 })
  })

  it('a backend Text reads as t() with its values, and as its English when the key is not known', async () => {
    await fc.assert(fc.property(pieces, fc.dictionary(name, value, { maxKeys: 6 }), fc.string(), fc.boolean(),
      (ps, vars, english, known) => {
        setLanguage('en', { prop: { text: textOf(ps) } })
        const key = known ? 'prop.text' : 'prop.unknown'
        const got = fromWire({ $t: key, v: vars, en: english })
        expect(got).toBe(known ? t('prop.text' as TextKey, Object.fromEntries(
          Object.entries(vars).map(([k, v]) => [k, String(v)]))) : english)
      }), { seed: 5102, numRuns: 400 })
  })

  it('a Text inside a Text is read first, and what it says is never read again as slots', async () => {
    await fc.assert(fc.property(fc.string({ minLength: 1, maxLength: 20 }), (inner) => {
      setLanguage('en', { prop: { outer: 'Could not open {what}.', inner } })
      const got = fromWire({ $t: 'prop.outer', v: { what: { $t: 'prop.inner', en: 'x' } }, en: 'y' })
      expect(got).toBe(`Could not open ${inner}.`)
    }), { seed: 5103, numRuns: 300 })
  })
})

describe('counted text', () => {
  it('English says "1 byte" only for exactly 1, and writes n as the language writes numbers', async () => {
    await fc.assert(fc.property(fc.oneof(fc.integer({ min: 0, max: 1e12 }), fc.constantFrom(0, 1, 1.5, 1000)),
      (n) => {
        const got = tn('code.files.bytes' as CountKey, n)
        expect(got).toBe(n === 1 ? '1 byte' : `${n.toLocaleString('en')} bytes`)
        const wired = fromWire({ $t: 'code.files.bytes', n, en: 'never' })
        expect(wired).toBe(got)
      }), { seed: 5104, numRuns: 300 })
  })
})
