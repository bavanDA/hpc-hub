// Steps that look at each character of a text once. A pattern such as /\.+$/ or /\{[^}]*\}/g starts again at every dot
// or brace: a long run of them from an agent, a file or the clipboard then held the window up for seconds.

/** s without the characters at its end that fit sign, a pattern for one character. */
export function dropEnd(s: string, sign: RegExp): string {
  let n = s.length
  while (n > 0 && sign.test(s[n - 1])) n--
  return s.slice(0, n)
}

/** Where what comes next at or after a place, or -1. Fast while the places asked for only go up; right for any. */
export function nextOf(text: string, what: string | RegExp): (from: number) => number {
  let at = -1, asked = Infinity
  const all = typeof what === 'string' ? null : new RegExp(what.source, 'g')
  const find = (from: number) => {
    if (!all) return text.indexOf(what as string, from)
    all.lastIndex = from
    return all.exec(text)?.index ?? -1
  }
  return (from) => {
    if (from < asked || (at >= 0 && at < from)) at = find(from)
    asked = from
    return at
  }
}

/** text up to its last end, with it: nothing after that can fit a pattern that ends in end. */
export const upToLast = (text: string, end: string): string => {
  const at = text.lastIndexOf(end)
  return at < 0 ? '' : text.slice(0, at + end.length)
}

type By = string | ((all: string, ...groups: string[]) => string)

/** text.replace(all, by) for a pattern that ends in }. */
export function replaceBraced(text: string, all: RegExp, by: By): string {
  const head = upToLast(text, '}')
  return head.replace(all, by as string) + text.slice(head.length)
}
