// The real app, end to end, in CI (.github/workflows/e2e-desktop.yml): the built window in the system's own webview
// (WebKitGTK on Linux, WebView2 on Windows) with the real backend behind it, driven through tauri-driver. It checks
// the few promises every start makes: the window opens, the page loads, the backend answers, the first screens
// draw from the backend's answers, and nothing went wrong on the way (the window's error lines in hpc-hub.log).
// No cluster, VPN or login is needed. Run from the repository's root:
//   node app/e2e/smoke.mjs --app <built app> --driver <tauri-driver> [--native-driver <msedgedriver>] [--out <dir>]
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
assert(opt.app && opt.driver, 'usage: smoke.mjs --app <built app> --driver <tauri-driver>')

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..')
const json = (path) => JSON.parse(readFileSync(join(ROOT, path), 'utf8'))
const VERSION = opt.version ?? json('app/src-tauri/tauri.conf.json').version
const EN = json('hpc_hub/locales/en.json')
const text = (key) => key.split('.').reduce((o, k) => o[k], EN)

// hpc_hub/core/paths.py log_dir, where the window's error lines go too (app.log, report/diskLog.ts)
const LOG = process.platform === 'win32' && !process.env.XDG_CACHE_HOME
  ? join(process.env.APPDATA ?? join(homedir(), 'AppData', 'Roaming'), 'HPC Hub', 'logs', 'hpc-hub.log')
  : join(process.env.XDG_CACHE_HOME ?? join(homedir(), '.cache'), 'hpc-hub', 'hpc-hub.log')

mkdirSync(opt.out, { recursive: true })
const steps = []
const step = async (name, fn) => {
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
  const [method, done] = [arguments[0], arguments[arguments.length - 1]]
  const T = window.__TAURI_INTERNALS__
  const id = 'e2e-' + Date.now()
  const timer = setTimeout(() => done({ error: 'no answer in 20 s' }), 20000)
  const handler = T.transformCallback((e) => {
    let m
    try { m = JSON.parse(e.payload) } catch (err) { return }
    if (m.id === id) { clearTimeout(timer); done(m) }
  })
  T.invoke('plugin:event|listen', { event: 'rpc', target: { kind: 'Any' }, handler })
    .then(() => T.invoke('rpc_send', { line: JSON.stringify({ jsonrpc: '2.0', id, method, params: {} }) }))
    .catch((err) => { clearTimeout(timer); done({ error: String(err) }) })`

// errors from here on, as the page's own catchers see them (components/report/catchers.ts); the ones before are in
// the log
const WATCH = `
  const seen = window.__e2eErrors = []
  addEventListener('error', (e) => seen.push(String(e.message || e.error)))
  addEventListener('unhandledrejection', (e) => seen.push(String((e.reason && e.reason.message) || e.reason)))`

const h1 = (s) => s.run('return Array.from(document.querySelectorAll("h1"), (h) => h.textContent.trim())')

async function smoke(s) {
  await step('the window opens and loads the page', async () => {
    // WebView2 is on about:blank first, ready and untitled, until the window opens the app's page
    await until('the page to load', async () =>
      (await s.run('return location.protocol !== "about:" && document.readyState')) === 'complete')
    console.log(`page: ${await s.run('return location.href')}`)
    await until('the title', async () => (await s.title()) === 'HPC Hub', 10_000)
    assert.equal(await s.run('return "__TAURI_INTERNALS__" in window'), true, 'the page is not in the Tauri window')
    await until('React to draw', () => s.run('return document.getElementById("root").childElementCount > 0'))
    await s.run(WATCH)
  })
  await step(`the backend answers app.version with ${VERSION}`, async () => {
    const m = await s.runAsync(RPC, 'app.version')
    assert.ok(!m.error, `app.version failed: ${JSON.stringify(m.error)}`)
    assert.equal(m.result.version, VERSION)
  })
  // the first start's first screen waits for preferences.get and setup.status (App.tsx): seeing it, both answered
  await step('the first screen draws from the backend (theme step)', () =>
    until('the theme step', async () => (await h1(s)).includes(text('app.welcome.look'))))
  await step('Continue opens the welcome with the clusters the backend lists', async () => {
    const [button] = await s.find(`//button[normalize-space()='${text('common.continue')}']`)
    assert.ok(button, 'no Continue button')
    await s.click(button)
    await until('the welcome', async () => (await h1(s)).includes(text('app.welcome.title')))
    const clusters = await s.run('return document.querySelectorAll("button[aria-pressed]").length')
    assert.ok(clusters > 0, 'the welcome lists no cluster')
  })
  await step('no page errors while the checks ran', async () => {
    await sleep(2_000)  // a late error, and the window's lines on their way to the log
    assert.deepEqual(await s.run('return window.__e2eErrors'), [])
  })
}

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

async function main() {
  const driver = await step('tauri-driver starts', () => startDriver(opt.driver, opt['native-driver']))
  let s
  try {
    // a session that doesn't start says little on its own: what runs, while the driver still waits for it
    const probe = setTimeout(diagnose, 25_000)
    s = await step('a session starts the app', () => openApp(resolve(opt.app))).finally(() => clearTimeout(probe))
    console.log(`webview: ${s.capabilities.browserName} ${s.capabilities.browserVersion ?? ''}`)
    try {
      await smoke(s)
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

main().then(() => console.log('all checks passed'), (e) => {
  console.error(e)
  diagnose()
  process.exitCode = 1
})
