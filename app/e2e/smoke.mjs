// The real app, end to end, in CI (.github/workflows/e2e-desktop.yml): the built window in the system's own webview
// (WebKitGTK on Linux, WebView2 on Windows) with the real backend behind it, driven through tauri-driver. It checks
// the few promises every start makes: the window opens, the page loads, the backend answers, the first screens
// draw from the backend's answers, and nothing went wrong on the way (the window's error lines in hpc-hub.log).
// No cluster, VPN or login is needed. Run from the repository's root:
//   node app/e2e/smoke.mjs --app <built app> --driver <tauri-driver> [--native-driver <msedgedriver>] [--out <dir>]
import { strict as assert } from 'node:assert'

import { ask, runApp, step, text, VERSION, WATCH } from './kit.mjs'
import { sleep, until } from './webdriver.mjs'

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
    const m = await ask(s, 'app.version')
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

runApp(smoke)
