// The app's error lines (recent.ts noteCaught: noted(), window errors) also go to the backend's log file,
// ~/.cache/hpc-hub/hpc-hub.log (app.log in hpc_hub/api/methods/app.py), so a tester's problems outlive a crash or a
// restart (2026-12-07). Kept small and safe: a line that repeats goes once and then as a count, a minute holds
// PER_MINUTE lines at most, each is cut to LINE_MAX, and anything like a password, token or cookie is hidden here
// before it leaves (the backend hides it again).
//
// Never a loop: a line that can't be sent is tried again a few times and then let go, and never goes to noted().

export type Sink = (line: string) => Promise<unknown>

export const LINE_MAX = 500  // characters of one line
export const QUEUE_MAX = 30  // lines waiting for the backend (it isn't up yet, or it stopped): the oldest go first
export const PER_MINUTE = 20  // lines sent in a minute at most: the rest are counted, and the count is sent
export const RETRY_MS = 3_000
export const TRIES = 5  // the backend still can't take it after this many: what waits is let go
const MINUTE = 60_000
const HIDDEN = '<hidden>'

let sink: Sink | null = null
const queue: string[] = []
let sending = false
let retry: ReturnType<typeof setTimeout> | undefined
let tries = 0
let minuteFrom = 0
let inMinute = 0
let leftOut = 0

/** rpc.ts hands over how a line is sent (a notification, so no answer is waited for and a failure is no failed
 * call in a report). Lines noted before that wait for it. */
export function setDiskSink(fn: Sink | null) {
  sink = fn
  void flush()
}

// The same patterns as hpc_hub/core/scrub.py's secrets (not its names and places: the log stays on this computer)
const SECRETS: [RegExp, string | ((...m: string[]) => string)][] = [
  [/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)/g, HIDDEN],
  [/\b((?:proxy-)?(?:authorization|cookie|set-cookie|x-api-key|x-auth-token)["']?[ \t]*[:=][ \t]*).+/gi, `$1${HIDDEN}`],
  [/\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}/gi, `$1 ${HIDDEN}`],
  [/\b([a-z][a-z0-9+.-]{0,31}:\/\/)[^/\s:@]+:[^/\s@]+@/gi, `$1<user>:${HIDDEN}@`],
  // a quoted value stays in its quotes, so what follows it is never taken as the value when the backend scrubs again;
  // it ends at its closing quote (a backslash escapes one), or at the line's end when it has none (cut); at most 256
  // characters each side of the name, so a long word full of names is read once, not once per name
  // a secret in a URL's query (?a=1&password=x&b=2): its value ends at the next &, #, quote or space
  [/(?<=[?&])([\w.-]{0,256}(?:password|passwd|passphrase|passcode|secret|token|api[_-]?key|cookie|session[_-]?id)[\w.-]{0,256}=|(?:pass|pwd|pw|otp|totp|pin)=)[^\s&#"']+/gi, `$1${HIDDEN}`],
  // an option's value after a space (--password VALUE); not one that names where the secret is (--token-file PATH)
  [/(?<![\w.-])(--?[\w-]{0,256}(?:password|passwd|passphrase|passcode|secret|token|api[_-]?key|cookie|session[_-]?id)[\w-]{0,256}(?<!file)(?<!path)(?<!dir)(?<!name)|-{1,2}(?:pass|pwd|pw|otp|totp|pin))([ \t]+)(?!-)[^\s"']+/gi, `$1$2${HIDDEN}`],
  // (a key in a URL's query, after ? or &, is the line above's)
  [/(["']?(?<![\w.?&-])(?:[\w.-]{0,256}(?:password|passwd|passphrase|passcode|secret|token|api[_-]?key|cookie|session[_-]?id)[\w.-]{0,256}|-{0,2}(?:pass|pwd|pw|otp|totp|pin))["']?[ \t]*[:=][ \t]*)(?:(")(?:[^"\\\n]|\\.)*\\?("|(?=\n)|$)|(')(?:[^'\\\n]|\\.)*\\?('|(?=\n)|$)|[^\s,;"'}\]]+)/gi,
    (_: string, key: string, dqOpen?: string, dqClose?: string, sqOpen?: string, sqClose?: string) =>
      `${key}${dqOpen ?? sqOpen ?? ''}${HIDDEN}${dqClose ?? sqClose ?? ''}`],
  [/\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*/g, HIDDEN],  // a JWT
  [/\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[\w-]{20,}|xox[abpr]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{35})/g, HIDDEN],
  [/\b[0-9a-fA-F]{32,}\b/g, HIDDEN],  // long hex: session ids
]

export const WORD_MAX = 8192  // longer than any token: a word the cut goes through is kept whole up to this

/** text cut to about n characters before its secrets are hidden: the cut moves to the end of the word it goes
 * through, so the patterns see a token whole, never a part too short to look like one (as hpc_hub/core/scrub.py
 * cut_words). A word longer than WORD_MAX is no token and is cut where it is. */
export function cutWords(text: string, n: number): string {
  if (text.length <= n) return text
  const head = text.slice(0, n)
  const rest = /^\S*/.exec(text.slice(n, n + WORD_MAX + 1))?.[0] ?? ''
  // the word's start: the last space in the WORD_MAX + 1 characters before the cut, found in one anchored pass
  const back = head.slice(Math.max(0, n - WORD_MAX - 1))
  const upToSpace = /^[\s\S]*\s/.exec(back)?.[0].length ?? 0
  return back.length - upToSpace + rest.length <= WORD_MAX ? head + rest : head
}

/** The line with what looks like a secret hidden, on one line, cut to LINE_MAX. */
export function clean(text: string): string {
  let s = cutWords(text, LINE_MAX * 4)  // a huge line must not keep the patterns busy
  for (const [re, to] of SECRETS) s = typeof to === 'string' ? s.replace(re, to) : s.replace(re, to)
  s = s.split(/\r?\n|\r/).map((l) => l.trim()).filter(Boolean).join(' | ')
  return s.length > LINE_MAX ? `${s.slice(0, LINE_MAX)} (cut)` : s
}

/** Repeats are sent at the first, the 10th, the 100th, ...: a check failing every minute while offline is a few
 * lines, not hundreds. */
const repeatSent = (n: number) => n === 1 || (n >= 10 && /^10+$/.test(String(n)))

/** A caught line, the n-th time it came (recent.ts counts them), for the log on disk. */
export function toDisk(text: string, n = 1) {
  if (!repeatSent(n)) return
  const now = Date.now()
  if (now - minuteFrom >= MINUTE) {
    if (leftOut > 0) push(`${leftOut} more lines left out (more than ${PER_MINUTE} in a minute)`)
    minuteFrom = now
    inMinute = 0
    leftOut = 0
  }
  if (inMinute >= PER_MINUTE) {
    leftOut++
    return
  }
  inMinute++
  push(clean(n > 1 ? `${text} (${n} times so far)` : text))
  void flush()
}

function push(line: string) {
  queue.push(line)
  if (queue.length > QUEUE_MAX) queue.shift()  // the backend can't take them yet: the newest are worth more
}

async function flush() {
  if (sending || !sink) return
  sending = true
  try {
    while (queue.length && sink) {
      const send = sink
      try {
        await Promise.resolve().then(() => send(queue[0]))
      } catch {  // quiet: not noted(), which would come straight back here; tried again a little later instead
        later()
        return
      }
      queue.shift()
      tries = 0
    }
  } finally {
    sending = false
  }
}

function later() {
  if (retry !== undefined) return
  if (++tries > TRIES) {  // the backend is gone for good: the lines in memory are still in a bug report
    queue.length = 0
    tries = 0
    return
  }
  retry = setTimeout(() => {
    retry = undefined
    void flush()
  }, RETRY_MS)
}

/** Tests only. */
export function forgetDisk() {
  queue.length = 0
  if (retry !== undefined) clearTimeout(retry)
  retry = undefined
  sending = false
  sink = null
  tries = 0
  minuteFrom = 0
  inMinute = 0
  leftOut = 0
}

/** Tests only: lines still waiting to be sent. */
export const waiting = () => [...queue]
