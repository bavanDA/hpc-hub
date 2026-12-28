// The first load of a module takes seconds when the disk is slow. Inside a test that is the test's time: it runs over
// its limit, goes on, and can break the tests after it (2026-12-22: 49 chat tests failed together, now and then).
// So what a test loads is loaded at the top of its file, where no limit runs. A test that needs the module anew
// (vi.resetModules) may load it again: then it comes from memory.
import { describe, expect, it } from 'vitest'

// every test file but this one (a glob never lists the file it is in)
const tests = import.meta.glob(['./**/*.test.{ts,tsx}'], { query: '?raw', import: 'default', eager: true }) as
  Record<string, string>

const AT_TOP = /^(?:import (?!type\b)[^']*|(?:const|let) [^;()]*? = await import\()'(\.[^']+)'/gm
const LOAD = /\bawait import\(\s*(?:\/\*.*?\*\/\s*)?'(\.[^']+)'/g

/** The app's modules this test file loads inside a function and not at its top. */
function lateLoads(file: string, text: string): string[] {
  const atTop = new Set([...text.matchAll(AT_TOP)].map((m) => m[1]))
  return [...text.matchAll(LOAD)].filter((m) => !atTop.has(m[1]))
    .map((m) => `${file}:${text.slice(0, m.index).split('\n').length} import ${m[1]} at the top of the file`)
}

describe('what a test loads', () => {
  it('is loaded at the top of its file', () => {
    expect(Object.keys(tests).length).toBeGreaterThan(200)  // this check looks at something
    expect(Object.entries(tests).flatMap(([file, text]) => lateLoads(file, text))).toEqual([])
  })

  it('the check sees a load inside a test, and lets one at the top be', () => {
    const inTest = "it('x', async () => {\n  const { a } = await import('./a')\n})"
    expect(lateLoads('x', inTest)).toEqual(['x:2 import ./a at the top of the file'])
    expect(lateLoads('x', `import type { A } from './a'\n${inTest}`)).toHaveLength(1)  // a type loads nothing
    for (const top of ["import './a'", "import {\n  b,\n} from './a'", "const { b,\n  c } = await import('./a')"]) {
      expect(lateLoads('x', `${top}\n${inTest}`)).toEqual([])
    }
  })
})
