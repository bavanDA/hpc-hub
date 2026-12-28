// What the real-app tests share (smoke.mjs, cluster.mjs): their options, one line for each step, the app started
// and closed around a test, and the log checked after it.
import { strict as assert } from 'node:assert'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'

import { openApp, sleep, startDriver, until } from './webdriver.mjs'

const { values: opt } = parseArgs({ options: {
  app: { type: 'string' }, driver: { type: 'string' }, 'native-driver': { type: 'string' },
  out: { type: 'string', default: 'e2e-out' }, version: { type: 'string' },
} })
assert(opt.app && opt.driver, 'usage: <test>.mjs --app <built app> --driver <tauri-driver>')

export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..')
export const json = (path) => JSON.parse(readFileSync(join(ROOT, path), 'utf8'))
export const VERSION = opt.version ?? json('app/src-tauri/tauri.conf.json').version
const EN = json('hpc_hub/locales/en.json')
/** The English words of key (hpc_hub/locales/en.json); texts: a whole group of them, by name. */
export const text = (key) => key.split('.').reduce((o, k) => o[k], EN)
export const texts = text

// hpc_hub/core/paths.py log_dir, where the window's error lines go too (app.log, report/diskLog.ts)
const LOG = process.platform === 'win32' && !process.env.XDG_CACHE_HOME
  ? join(process.env.APPDATA ?? join(homedir(), 'AppData', 'Roaming'), 'HPC Hub', 'logs', 'hpc-hub.log')
  : join(process.env.XDG_CACHE_HOME ?? join(homedir(), '.cache'), 'hpc-hub', 'hpc-hub.log')

mkdirSync(opt.out, { recursive: true })
const steps = []
export const step = async (name, fn) => {
  const at = Date.now()
  try {
    const got = await fn()
    steps.push(`ok   ${name} (${((Date.now() - at) / 1000).toFixed(1)} s)`)
    console.log(`ok   ${name}`)
    return got
  } catch (e) {
    steps.push(`FAIL ${name}: ${e.message}`)
    console.log(`FAIL ${name}`)
    throw e
  }
}

// One JSON-RPC call to the backend the way the page makes them (rpc.ts: rpc_send, the answer as an "rpc" event),
// with an id the page's own calls never use (they are numbers), so the page leaves its answer alone.
const RPC = `
  const [method, params, done] = arguments
  const T = window.__TAURI_INTERNALS__
  const id = 'e2e-' + Date.now()
  const timer = setTimeout(() => done({ error: 'no answer in 20 s' }), 20000)
  const handler = T.transformCallback((e) => {
    let m
    try { m = JSON.parse(e.payload) } catch (err) { return }
    if (m.id === id) { clearTimeout(timer); done(m) }
  })
  T.invoke('plugin:event|listen', { event: 'rpc', target: { kind: 'Any' }, handler })
    .then(() => T.invoke('rpc_send', { line: JSON.stringify({ jsonrpc: '2.0', id, method, params }) }))
    .catch((err) => { clearTimeout(timer); done({ error: String(err) }) })`

export const ask = (s, method, params = {}) => s.runAsync(RPC, method, params)

// errors from here on, as the page's own catchers see them (components/report/catchers.ts); the ones before are in
// the log
export const WATCH = `
  const seen = window.__e2eErrors = []
  addEventListener('error', (e) => seen.push(String(e.message || e.error)))
  addEventListener('unhandledrejection', (e) => seen.push(String((e.reason && e.reason.message) || e.reason)))`

/** The log of this start, from its "HPC Hub started" line on (core/applog.py): the window's error lines start with
 * "window: " (api/methods/app.py), and every backend error leaves a traceback. */
function checkLog() {
  assert.ok(existsSync(LOG), `no log at ${LOG}`)
  const lines = readFileSync(LOG, 'utf8').split(/\r?\n/)
  const start = lines.findLastIndex((l) => l.includes('HPC Hub started'))
  assert.ok(start >= 0, 'the log has no start line')
  const run = lines.slice(start)
  console.log(`--- ${LOG}\n${run.join('\n')}\n---`)
  const bad = run.filter((l) => l.includes('window: ') || l.includes('Traceback'))
  assert.deepEqual(bad, [], 'the window or the backend logged errors')
}

/** What a failure needs to be understood: the logs of the window and the backend, and on Windows which of the app's
 * and WebView2's processes run, with their command lines (the driver passes WebView2 its debugging port there). */
function diagnose() {
  for (const name of ['window.log', 'hpc-hub.log']) {
    const path = join(dirname(LOG), name)
    const end = existsSync(path) ? readFileSync(path, 'utf8').split(/\r?\n/).slice(-60).join('\n') : '(none)'
    console.log(`--- ${path} (end)\n${end}`)
  }
  if (process.platform !== 'win32') return
  try {
    console.log(execFileSync('powershell', ['-NoProfile', '-Command', 'Get-CimInstance Win32_Process | Where-Object ' +
      "{ $_.Name -match 'hpc-hub|msedgewebview2|msedgedriver|python' } | Format-List ProcessId,ParentProcessId," +
      'Name,CommandLine'], { encoding: 'utf8', timeout: 30_000 }))
  } catch (e) {
    console.log(`no process list: ${e.message}`)
  }
}

/** Before a test that changes settings: the app must have a home of the test's own (E2E_HOME, its settings and logs
 * inside) and be at its first start, so nobody's own settings or logins are touched. */
export async function ownHome(s) {
  const home = process.env.E2E_HOME
  const linux = ['XDG_DATA_HOME', 'XDG_RUNTIME_DIR']  // the keyring's files and the session's sockets
  for (const name of ['XDG_CONFIG_HOME', 'XDG_CACHE_HOME', ...(process.platform === 'linux' ? linux : [])]) {
    assert.ok(home && process.env[name]?.startsWith(home), `${name} must be inside E2E_HOME: run app/e2e/linux.sh`)
  }
  const { result } = await until('the setup', async () => {
    const m = await ask(s, 'setup.status')
    return m.result && m
  })
  assert.equal(result.first_run, true, 'the app has been set up here before: this test needs a first start')
}

/** Starts the app, runs check(session) in it, and closes it: a picture, the steps and the logs stay in --out. */
async function main(check) {
  const driver = await step('tauri-driver starts', () => startDriver(opt.driver, opt['native-driver']))
  let s
  try {
    // a session that doesn't start says little on its own: what runs, while the driver still waits for it
    const probe = setTimeout(diagnose, 25_000)
    s = await step('a session starts the app', () => openApp(resolve(opt.app))).finally(() => clearTimeout(probe))
    console.log(`webview: ${s.capabilities.browserName} ${s.capabilities.browserVersion ?? ''}`)
    try {
      await check(s)
    } finally {
      const png = await s.screenshot().catch((e) => console.log(`no screenshot: ${e.message}`))
      if (png) writeFileSync(join(opt.out, 'window.png'), Buffer.from(png, 'base64'))
      await s.delete().catch((e) => console.log(`the session did not close: ${e.message}`))
    }
    await sleep(3_000)  // the backend writes its last lines as the window closes
    await step('the log has no errors from this start', checkLog)
  } finally {
    driver.stop()
    writeFileSync(join(opt.out, 'steps.txt'), steps.join('\n') + '\n')
  }
}

export const runApp = (check) => main(check).then(() => console.log('all checks passed'), (e) => {
  console.error(e)
  diagnose()
  process.exitCode = 1
})
