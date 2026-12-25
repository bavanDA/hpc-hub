// The real app without a cluster, from a first start: a theme is picked, the clusters are skipped, every page and every
// part of Settings opens, and the next load of the window remembers it all. No network login is needed, so it runs on
// each system. It changes the app's settings, so it runs only in a home of its own:
// bash app/e2e/linux.sh pages (.github/workflows/e2e-desktop.yml).
import { strict as assert } from 'node:assert'

import { ask, ownHome, runApp, step, text, WATCH } from './kit.mjs'
import { screen } from './screen.mjs'
import { sleep, until } from './webdriver.mjs'

// each page of the sidebar with words that only the page itself draws, not the window around it. Papers is not here: it
// is in the sidebar only after Settings turns it on (components/app/pages.ts)
const PAGES = {
  clusters: 'clusters.addServer.open', projects: 'app.projects.none.title', terminals: 'terminals.page.nothingOpen',
  code: 'code.start.title', agents: 'terminals.agents.running.none', jobs: 'clusters.none.title',
  usage: 'clusters.none.title', files: 'clusters.none.title',
}
const SETTINGS = {
  general: 'app.settings.themes.charcoal', clusters: 'app.settings.clustersNote', terminals: 'app.settings.monoFont',
  phone: 'app.settings.phonePage.title', updates: 'app.update.check', help: 'app.about.report', advanced: 'app.settings.advancedNote',
}

async function pages(s) {
  const { press, see, one, button } = screen(s)
  const theme = () => s.run('return document.documentElement.dataset.theme')
  const drawn = () => until('the page', () => s.run('return document.getElementById("root")?.childElementCount > 0'))
  const sidebar = () => one('the sidebar', button(text('app.sidebar.pages.clusters')), 60_000)

  await step('the first screen: a theme is picked and shows right away', async () => {
    await drawn()
    await ownHome(s)
    await s.click(await one('Dark', `//button[starts-with(normalize-space(), '${text('app.settings.themes.dark')}')]`))
    await until('the dark theme', async () => (await theme()) === 'dark')
    await press(text('common.continue'))
  })
  await step('the clusters are skipped', async () => {
    await press(text('app.welcome.without'))
    await sidebar()
    await s.run(WATCH)
  })
  for (const [id, own] of Object.entries(PAGES)) {
    await step(`the page ${id} opens`, async () => {
      const name = text(`app.sidebar.pages.${id}`)
      await press(name)
      await one(`the title ${name}`, `//header//*[normalize-space()='${name}']`)  // three pages say the same words
      await see(text(own))
    })
  }
  await step('every part of Settings opens', async () => {
    await press(text('app.sidebar.settings'))
    await sleep(500)  // the window has come to rest: a click lands where its button is
    for (const [id, own] of Object.entries(SETTINGS)) {
      await press(text(`app.settings.pages.${id}`))
      await see(text(own))
    }
  })
  await step('no page errors while the checks ran', async () => {
    await sleep(2_000)
    assert.deepEqual(await s.run('return window.__e2eErrors'), [])
  })
  await step('the window loads again: no welcome, and the same theme', async () => {
    await s.run('delete window.__e2eErrors; location.reload()')
    await until('the new page', async () => (await s.run('return document.readyState')) === 'complete')
    const kept = await until('the backend', async () => {
      const [setup, prefs] = [await ask(s, 'setup.status'), await ask(s, 'preferences.get')]
      return setup.result && prefs.result && { first: setup.result.first_run, theme: prefs.result.appearance }
    })
    assert.deepEqual(kept, { first: false, theme: 'dark' })
    await sidebar()
    await sleep(1_000)  // the page has those answers too: a welcome would be drawn by now
    assert.equal(await s.run('return document.body.innerText.includes(arguments[0])', text('app.welcome.look')), false)
    assert.equal(await theme(), 'dark')
  })
}

runApp(pages)
