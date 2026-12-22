// Commands, paths, file names and dates in a text read from the right (Persian, Arabic). The browser gives the signs at
// their ends the direction of the text around them, so "--force" was drawn as "force--" and "./run.sh" as "run.sh/."
// (2026-12-22). Each such stretch is drawn on its own, from the left; a copy gets the same characters as before.

export const RIGHT = /[\u0590-\u08ff\ufb1d-\ufefc]/  // letters read from the right

const PAIRS: Record<string, string> = { '(': ')', '[': ']', '{': '}', '"': '"', "'": "'", '`': '`' }
const many = (s: string, c: string) => s.split(c).length - 1

/** Is a sign at the end of s only half a pair: its other half stands in the words around it? */
function half(s: string, sign: string): boolean {
  for (const [a, b] of Object.entries(PAIRS)) {
    if (sign === a && a === b) return many(s, a) % 2 === 1
    if (sign === a) return many(s, a) > many(s, b)
    if (sign === b) return many(s, b) > many(s, a)
  }
  return false
}

/** Where the stretches read from the left are in text: [start, end), the marks of the sentence and the list left out. */
export function ltrRuns(text: string): [number, number][] {
  const out: [number, number][] = []
  for (const m of text.matchAll(/[!-~](?:[ -~]*[!-~])?/g)) {
    let s = m[0], at = m.index
    const cut = (n: number) => { at += n; s = s.slice(n) }
    const before = at === 0 || text[at - 1] === '\n'
    if (before) cut(/^(?:[-*+>]|\d+[.)])\s+/.exec(s)?.[0].length ?? 0)  // a list's mark
    cut(/^[.,:;!?)\]}]+\s+/.exec(s)?.[0].length ?? 0)  // the end of what stands before it
    for (let k = 0; k < 8; k++) {
      const end = /(?<=[\w)\]}"'`/&*])[.,:;!?]+$/.exec(s)?.[0].length ?? 0  // the sentence's own, not "cd .."
      if (end) s = s.slice(0, -end)
      const whole = PAIRS[s[0]] && s.at(-1) === PAIRS[s[0]] && s.length > 2 && !/[()[\]{}"'`]/.test(s.slice(1, -1))
      if (whole) { cut(1); s = s.slice(0, -1) } else if (half(s, s[0])) cut(1)
      else if (half(s, s.at(-1) ?? '')) s = s.slice(0, -1)
      else if (!end) break
    }
    cut(s.length - s.trimStart().length)
    s = s.trimEnd()
    if (s && !/^[.,:;!?]+$/.test(s)) out.push([at, at + s.length])
  }
  return out
}

/** Would the text around it draw it in another order? Not one that starts and ends with a letter, or a number alone. */
export const turns = (run: string) => !/^[A-Za-z](?:.*[A-Za-z])?$/.test(run) && (/[A-Za-z]/.test(run) || /\d/.test(run) && /[^\d\s]/.test(run))
