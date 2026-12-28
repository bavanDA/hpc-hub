/** The end of a path as compilers write it, with its line: main.c:12:5, thesis.tex:40. */
const PLACE = /\.(?:py|c|cc|cpp|cxx|h|hpp|cu|f|f90|f95|f03|jl|r|R|m|sh|tex):(\d+)/g

/** The first file and line that a compiler's message names, or null. */
export function compilerSpot(message: string): { path: string; line: number } | null {
  for (const m of message.matchAll(PLACE)) {
    let from = m.index  // back over the characters a path has
    while (from > 0 && /[\w./~+-]/.test(message[from - 1])) from--
    if (from < m.index) return { path: message.slice(from, m.index + m[0].lastIndexOf(':')), line: Number(m[1]) }
  }
  return null
}
