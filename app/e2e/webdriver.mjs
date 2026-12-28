// A WebDriver client in plain fetch calls, and tauri-driver started and stopped around it: the real-app checks
// (smoke.mjs) need no npm package, so CI installs nothing new from npm for them.
import { spawn } from 'node:child_process'

const PORT = 4444

/** tauri-driver on PORT; it starts WebKitWebDriver (Linux) or msedgedriver (Windows, nativeDriver) itself. */
export async function startDriver(driver, nativeDriver) {
  const args = ['--port', String(PORT), ...(nativeDriver ? ['--native-driver', nativeDriver] : [])]
  const child = spawn(driver, args, { stdio: ['ignore', 'inherit', 'inherit'] })
  const exited = new Promise((resolve) => child.once('exit', (code) => resolve(code)))
  const end = Date.now() + 30_000
  while (Date.now() < end) {
    const code = await Promise.race([exited, sleep(500).then(() => undefined)])
    if (code !== undefined) throw new Error(`tauri-driver ended at start (exit ${code})`)
    const up = await fetch(`http://127.0.0.1:${PORT}/status`).then((r) => r.ok, () => false)
    if (up) return { stop: () => child.kill() }
  }
  child.kill()
  throw new Error('tauri-driver did not answer on its port in 30 s')
}

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function wd(method, path, body) {
  const r = await fetch(`http://127.0.0.1:${PORT}${path}`, {
    method, headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  let json
  try {
    json = JSON.parse(text)
  } catch (e) {
    throw new Error(`${method} ${path}: HTTP ${r.status}, not JSON (${e.message}): ${text.slice(0, 300)}`)
  }
  if (!r.ok || json.value?.error) throw new Error(`${method} ${path}: HTTP ${r.status} ${text.slice(0, 800)}`)
  return json.value
}

/** A session with the app at path: the driver starts it, and delete() closes it. */
export async function openApp(path) {
  const capabilities = { alwaysMatch: { 'tauri:options': { application: path } } }
  const made = await wd('POST', '/session', { capabilities })
  const s = `/session/${made.sessionId}`
  await wd('POST', `${s}/timeouts`, { script: 30_000, pageLoad: 60_000, implicit: 0 })
  return {
    capabilities: made.capabilities,
    run: (script, ...args) => wd('POST', `${s}/execute/sync`, { script, args }),
    /** script's last argument is the callback that ends it */
    runAsync: (script, ...args) => wd('POST', `${s}/execute/async`, { script, args }),
    title: () => wd('GET', `${s}/title`),
    find: async (xpath) => {
      const found = await wd('POST', `${s}/elements`, { using: 'xpath', value: xpath })
      return found.map((e) => Object.values(e)[0])
    },
    click: (element) => wd('POST', `${s}/element/${element}/click`, {}),
    type: (element, text) => wd('POST', `${s}/element/${element}/value`, { text }),
    screenshot: () => wd('GET', `${s}/screenshot`),
    delete: () => wd('DELETE', s),
  }
}

/** Polls check (a function that returns a truthy value when done) until it is, or fails saying what. */
export async function until(what, check, ms = 60_000) {
  const end = Date.now() + ms
  let last
  while (Date.now() < end) {
    try {
      const v = await check()
      if (v) return v
    } catch (e) {
      last = e
    }
    await sleep(500)
  }
  throw new Error(`waited ${ms / 1000} s for ${what}${last ? `; last error: ${last.message}` : ''}`)
}
