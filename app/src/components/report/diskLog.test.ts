import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { clean, cutWords, forgetDisk, LINE_MAX, PER_MINUTE, QUEUE_MAX, setDiskSink, TRIES, RETRY_MS, waiting, WORD_MAX } from './diskLog'
import { caughtLines, forgetAll, noteCaught, noted } from './recent'

let sent: string[]

function working() {
  const sink = vi.fn(async (line: string) => { sent.push(line) })
  setDiskSink(sink)
  return sink
}

const settle = () => vi.advanceTimersByTimeAsync(0)

beforeEach(() => {
  vi.useFakeTimers()
  forgetAll()
  forgetDisk()
  sent = []
})
afterEach(() => {
  forgetDisk()
  forgetAll()
  vi.useRealTimers()
})

describe('the app error lines go to the log on disk', () => {
  it('sends a noted line once, as it reads in a report', async () => {
    working()
    noted('Could not list the places')(new Error('timed out on login.example.edu'))
    await settle()
    expect(sent).toEqual(['Could not list the places: timed out on login.example.edu'])
  })

  it('sends a caught window error too', async () => {
    working()
    noteCaught('TypeError: x is undefined')
    await settle()
    expect(sent).toEqual(['TypeError: x is undefined'])
  })

  it('leaves out a failed call rpc.ts keeps already, as the report does', async () => {
    working()
    const { noteFailure } = await import('./recent')
    const e = new Error('No such job')
    noteFailure('jobs.cancel', e.message, 3, e)
    noted('Could not cancel')(e)
    await settle()
    expect(sent).toEqual([])
  })

  it('sends lines in the order they came', async () => {
    working()
    for (const t of ['first', 'second', 'third']) noteCaught(t)
    await settle()
    expect(sent).toEqual(['first', 'second', 'third'])
  })
})

describe('a line that repeats', () => {
  it('goes the first time, then as a count at 10 and 100', async () => {
    working()
    for (let i = 0; i < 120; i++) noteCaught('Could not check n0042: offline')
    await settle()
    expect(sent).toEqual([
      'Could not check n0042: offline',
      'Could not check n0042: offline (10 times so far)',
      'Could not check n0042: offline (100 times so far)',
    ])
  })

  it('still counts once on its line for a report', async () => {
    working()
    for (let i = 0; i < 3; i++) noteCaught('same')
    await settle()
    expect(sent).toEqual(['same'])
    expect(caughtLines()).toHaveLength(1)
    expect(caughtLines()[0]).toContain('same (3 times)')
  })

  it('a minute holds PER_MINUTE lines, and the rest are sent as a count after it', async () => {
    working()
    for (let i = 0; i < PER_MINUTE + 7; i++) noteCaught(`distinct ${i}`)
    await settle()
    expect(sent).toHaveLength(PER_MINUTE)
    await vi.advanceTimersByTimeAsync(61_000)
    noteCaught('later')
    await settle()
    expect(sent.slice(PER_MINUTE)).toEqual([`7 more lines left out (more than ${PER_MINUTE} in a minute)`, 'later'])
  })
})

describe('a send that fails', () => {
  it('never comes back to noted(), never throws, and is let go after a few tries', async () => {
    const sink = vi.fn(async () => { throw new Error('The backend has stopped') })
    setDiskSink(sink)
    expect(() => noteCaught('Could not save')).not.toThrow()
    await settle()
    for (let i = 0; i < TRIES + 2; i++) await vi.advanceTimersByTimeAsync(RETRY_MS)
    expect(sink).toHaveBeenCalledTimes(TRIES + 1)
    expect(caughtLines()).toHaveLength(1)  // only the line itself: the failed send was not noted
    expect(waiting()).toEqual([])
  })

  it('a sink that throws at once is the same', async () => {
    const sink = vi.fn(() => { throw new Error('no invoke') })
    setDiskSink(sink)
    expect(() => noted('Could not open')(new Error('gone'))).not.toThrow()
    await settle()
    expect(caughtLines()).toHaveLength(1)
    expect(waiting()).toEqual(['Could not open: gone'])
  })

  it('a backend that comes up in time gets what waited', async () => {
    let up = false
    setDiskSink(async (line) => {
      if (!up) throw new Error('The backend has stopped')
      sent.push(line)
    })
    noteCaught('early one')
    await settle()
    expect(sent).toEqual([])
    up = true
    await vi.advanceTimersByTimeAsync(RETRY_MS)
    expect(sent).toEqual(['early one'])
    expect(waiting()).toEqual([])
  })

  it('lines from before rpc.ts set the sink wait for it, a few at most', async () => {
    for (let i = 0; i < 20; i++) noteCaught(`before ${i}`)
    await vi.advanceTimersByTimeAsync(61_000)  // the next minute: these are not too many for it
    for (let i = 20; i < QUEUE_MAX + 5; i++) noteCaught(`before ${i}`)
    expect(waiting()).toHaveLength(QUEUE_MAX)
    working()
    await settle()
    expect(sent[0]).toBe('before 5')
    expect(sent).toHaveLength(QUEUE_MAX)
  })
})

describe('what is written', () => {
  it.each([
    ['Sign in failed: password=hunter2xyz', 'hunter2xyz'],
    ['Request failed {"token": "s3cr3t-t0ken-value"}', 's3cr3t-t0ken-value'],
    ['Fetch failed: Authorization: Bearer abcdefgh12345678', 'abcdefgh12345678'],
    ['Headers: Cookie: sessionid=deadbeef0001', 'deadbeef0001'],
    ['Could not open https://jdoe:pa55word@login.example.edu/x', 'pa55word'],
    ['Saved jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJqZG9lIn0.c2lnbmF0dXJl', 'eyJzdWIiOiJqZG9lIn0'],
    ['gh says ghp_abcdefghijklmnopqrstuvwxyz0123', 'ghp_abcdefghijklmnopqrstuvwxyz0123'],
    ['session 0123456789abcdef0123456789abcdef expired', '0123456789abcdef0123456789abcdef'],
  ])('hides the secret in %s', async (line, secret) => {
    working()
    noteCaught(line)
    await settle()
    expect(sent).toHaveLength(1)
    expect(sent[0]).not.toContain(secret)
    expect(sent[0]).toContain('<hidden>')
  })

  it('keeps what is no secret', () => {
    expect(clean('Could not reach login.example.edu for jdoe on n0042')).toBe(
      'Could not reach login.example.edu for jdoe on n0042')
  })

  it('cuts a long line', async () => {
    working()
    noteCaught('x'.repeat(50_000))
    await settle()
    expect(sent[0]).toHaveLength(LINE_MAX + ' (cut)'.length)
    expect(sent[0].endsWith(' (cut)')).toBe(true)
  })

  it('makes many lines one', () => {
    expect(clean('Could not save\n  at save (main.js:1)\r\n\n  at click (main.js:2)\n')).toBe(
      'Could not save | at save (main.js:1) | at click (main.js:2)')
  })

  it('leaves no part of a secret that the cut before hiding goes through', () => {
    const jwt = `eyJ${'a'.repeat(40)}.${'b'.repeat(40)}.${'c'.repeat(40)}`
    const token = `ghp_${'Z'.repeat(36)}`
    for (let at = LINE_MAX * 4 - 130; at < LINE_MAX * 4 + 5; at++) {
      for (const secret of [jwt, token, `Bearer ${'k'.repeat(30)}`]) {
        // blank lines go when the lines are made one: the secret's surviving part ends up inside LINE_MAX
        const out = clean(`Could not sign in\n${' '.repeat(at)}\n${secret} after`)
        for (const piece of ['aaaaaaaa', 'bbbbbbbb', 'cccccccc', 'ZZZZZZZZ', 'kkkkkkkk', 'eyJaaa', 'ghp_Z']) {
          expect(out).not.toContain(piece)
        }
      }
    }
  })

  it('hides passcode and one-time code flags as the backend does', () => {
    for (const line of ['passcode=482913', 'duo --otp=482913', 'vpn --pass=482913', 'tool --pwd=482913', 'pin=482913']) {
      expect(clean(line)).not.toContain('482913')
    }
  })

  it('keeps a quoted secret in its quotes, so what follows stays', () => {
    expect(clean("Login(username='jdoe', password='s3cret-pw') ok")).toBe("Login(username='jdoe', password='<hidden>') ok")
  })

  it('hides a quoted value whole when it is cut before its closing quote or holds an escaped quote', () => {
    expect(clean('password="correct horse battery')).toBe('password="<hidden>')
    expect(clean("api_key='one two\nnext line")).toBe("api_key='<hidden> | next line")
    expect(clean('api_key: "abc\\"def" tail')).toBe('api_key: "<hidden>" tail')
    const out = clean(`${'x'.repeat(LINE_MAX * 4 - 20)} password="correct horse battery staple" tail`)
    expect(out).not.toContain('correct')
    expect(out).not.toContain('horse')
  })

  it('cuts a long line in about the time it takes to read it', () => {
    vi.useRealTimers()  // performance.now() as it is: the fake timers stop it
    const line = `${'x'.repeat(WORD_MAX)} ${'y'.repeat(100)}`
    const start = performance.now()
    for (let i = 0; i < 50; i++) {
      expect(cutWords(line, WORD_MAX + 50)).toBe(line)
      expect(cutWords('x'.repeat(3 * WORD_MAX), 2 * WORD_MAX)).toBe('x'.repeat(2 * WORD_MAX))
    }
    expect(performance.now() - start).toBeLessThan(1000)
  })

  it.each([
    ['run --password hunter2 next', 'run --password <hidden> next'],  // an option's value after a space
    ['login --token abc123 --verbose', 'login --token <hidden> --verbose'],
    ['mysql -u jdoe --db-password s3cr3t -h db', 'mysql -u jdoe --db-password <hidden> -h db'],
    ['duo --otp 123456', 'duo --otp <hidden>'],
    ['ssh --token-file /etc/hpc/tok', 'ssh --token-file /etc/hpc/tok'],  // names where the secret is
    ['cmd --password --verbose', 'cmd --password --verbose'],  // no value: the next option
    ['password=Tr0ub4dor&3 next', 'password=<hidden> next'],  // an & is part of the value
    ['https://h.example.edu/x?a=1&password=x&b=2', 'https://h.example.edu/x?a=1&password=<hidden>&b=2'],
    ['GET /cb?token=abc&state=ok&api_key=def#top', 'GET /cb?token=<hidden>&state=ok&api_key=<hidden>#top'],
  ])('hides an option value or a value with an ampersand: %s', (line, kept) => {
    expect(clean(line)).toBe(kept)
    expect(clean(kept)).toBe(kept)
  })

  it.each([  // keys that name a secret with a long name around it, as configuration files have them
    ['fs.s3a.bucket.nyc-tlc-trip-records-production-archive-2024-us-east-1.secret.key', 'wJalrXUtnFEMI/K7MDENG/bPxRfi'],
    ['spring.cloud.gcp.secretmanager.projects.my-company-analytics-platform-prod-123456.secrets.db', 'hunter2hunter2'],
    ['--hpc-hub-very-long-option-name-for-the-cluster-login-node-sso-session-token', 'abc123def456'],
    ['x-amz-security-token-for-the-temporary-session-credentials-issued-by-sts-assume-role-with-saml', 'FQoGZXIvYXdz'],
  ])('hides a secret whose key has a long name around it: %s', (key, value) => {
    expect(clean(`conf ${key}=${value} next`)).toBe(`conf ${key}=<hidden> next`)
  })

  it('cleans a long word full of secret names in about the time it takes to read it', () => {
    vi.useRealTimers()  // performance.now() as it is: the fake timers stop it
    const words = ['password'.repeat(WORD_MAX / 8), 'secret_'.repeat(WORD_MAX).slice(0, WORD_MAX),
      'token.'.repeat(WORD_MAX).slice(0, WORD_MAX), 'api-key'.repeat(WORD_MAX).slice(0, WORD_MAX),
      '&password'.repeat(WORD_MAX).slice(0, WORD_MAX), '--password'.repeat(WORD_MAX).slice(0, WORD_MAX)]
    for (const w of words) expect(clean(w)).toMatch(new RegExp(`^${w.slice(0, 100)}`))  // no secret: kept
    const plain = Array(words.length).fill('a quick brown fox '.repeat(WORD_MAX / 18))  // as long, in short words
    const fastest = (texts: string[]) => {  // of five: a busy computer's pauses aren't the cleaner's
      const rounds: number[] = []
      for (let i = 0; i < 5; i++) {
        const start = performance.now()
        for (const w of texts) clean(w)
        rounds.push(performance.now() - start)
      }
      return Math.min(...rounds)
    }
    const took = fastest(words)
    const usual = fastest(plain)
    expect(took, `a line of short words took ${usual} ms`).toBeLessThan(Math.max(50, 10 * usual))  // old: 1000 times
    expect(clean(`${words[0].slice(0, 200)} db_password=hunter2`)).toBe(`${words[0].slice(0, 200)} db_password=<hidden>`)
    expect(clean('my.app.session_id.backup: abc123')).toBe('my.app.session_id.backup: <hidden>')
  })

  it('hides a private key whole', () => {
    const out = clean('key: -----BEGIN OPENSSH PRIVATE KEY-----\nabc\ndef\n-----END OPENSSH PRIVATE KEY----- done')
    expect(out).not.toContain('abc')
    expect(out).toContain('done')
  })
})

describe('the demo', () => {
  it('has an answer for app.log, so a noted line never breaks it', async () => {
    const { answers } = await import('../../demo/clusters')
    expect(answers['app.log']).toBeNull()  // demoCall turns down only a method with no answer at all
  })
})
