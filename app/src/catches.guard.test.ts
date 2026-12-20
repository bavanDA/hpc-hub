// No failure is let go without a word (2026-12-06, the owner: "silent is bad, log or show an error whenever something
// bad happens"). A catch that does nothing, or only gives a stand-in value, either keeps the failure for a bug report
// (noted() in report/recent.ts, a toast) or says on its line why silence is right: `// quiet: <why>`.
import { describe, expect, it } from 'vitest'

const sources = import.meta.glob(['./**/*.{ts,tsx}', '!./**/*.test.{ts,tsx}', '!./demo/**'],
  { query: '?raw', import: 'default', eager: true }) as Record<string, string>

const COMMENTS = String.raw`(?:\s|//[^\n]*|/\*[\s\S]*?\*/)*`
// catch { } with nothing but comments in it, and .catch(() => {}) or .catch(() => <a stand-in value>)
const EMPTY_BLOCK = new RegExp(String.raw`catch\s*(?:\([^)]*\))?\s*\{${COMMENTS}\}`, 'g')
const EMPTY_ARROW = new RegExp(String.raw`\.catch\(\s*\(\s*\w*\s*\)\s*=>\s*(?:\{${COMMENTS}\}|undefined|null|false|true|\[\]|''|""|\d+)\s*\)`, 'g')
// catch { return <a stand-in> } and catch { ... } with no name for the error: it can't be kept
const UNNAMED = /catch\s*\{/g

// The mutation job's Stryker rewrites a changed file in place, each mutant beside the original (an empty catch among
// them): the file it has instrumented is not the source
const STRYKER = 'stryMutAct_9fa48'

/** Each silent catch with no `quiet:` on its line, as "file:line  text". */
export function silent(files: Record<string, string>): string[] {
  const found: string[] = []
  for (const [file, text] of Object.entries(files)) {
    if (text.includes(STRYKER)) continue
    for (const re of [EMPTY_BLOCK, EMPTY_ARROW, UNNAMED]) {
      for (const m of text.matchAll(re)) {
        const end = text.indexOf('\n', m.index + m[0].length)
        const line = text.slice(m.index, end < 0 ? undefined : end)
        if (line.includes('quiet:')) continue
        const at = `${file}:${text.slice(0, m.index).split('\n').length}`
        if (!found.some((f) => f.startsWith(`${at} `))) found.push(`${at}  ${line.trim().slice(0, 80)}`)
      }
    }
  }
  const lineOf = (f: string) => Number(f.split('  ')[0].split(':').pop())
  return found.sort((a, b) => a.split(':')[0].localeCompare(b.split(':')[0]) || lineOf(a) - lineOf(b))
}

describe('no failure is let go without a word', () => {
  it('finds the sources', () => {
    expect(Object.keys(sources).length).toBeGreaterThan(100)
  })
  it('each silent catch says why on its line', () => {
    expect(silent(sources)).toEqual([])
  })
  it('the rule sees each kind of silent catch, and lets a reason or a kept failure through', () => {
    const bad = {
      'a.ts': 'try { x() } catch {}\nf().catch(() => {})\ng().catch(() => null)\ntry { y() } catch { return 1 }',
      'b.ts': 'try { x() } catch (e) {\n  // nothing\n}',
    }
    expect(silent(bad).map((f) => f.split('  ')[0])).toEqual(['a.ts:1', 'a.ts:2', 'a.ts:3', 'a.ts:4', 'b.ts:1'])
    const good = {
      'c.ts': [
        'try { x() } catch { /* quiet: gone is what we wanted */ }',
        "f().catch(() => {})  // quiet: rpc.ts keeps the failed call",
        "g().catch(noted('Could not list the places'))",
        'try { y() } catch (e) { toast(String(e)) }',
      ].join('\n'),
    }
    expect(silent(good)).toEqual([])
  })
  it("leaves out a file Stryker has instrumented, and only that one", () => {
    const files = {
      'd.ts': `function ${STRYKER}(id) {}\ntry { x() } catch (e) { ${STRYKER}("1") ? {} : toast(String(e)) }\ntry { y() } catch {}`,
      'e.ts': 'try { x() } catch {}',
    }
    expect(silent(files).map((f) => f.split('  ')[0])).toEqual(['e.ts:1'])
  })
})
