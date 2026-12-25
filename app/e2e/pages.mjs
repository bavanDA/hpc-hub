// The real app without a cluster, from a first start: a theme is picked, the clusters are skipped, every page and every
// part of Settings opens, and the next load of the window remembers it all. No network login is needed, so it runs on
// each system. Run from the repository's root:
//   node app/e2e/pages.mjs --app <built app> --driver <tauri-driver> [--native-driver <msedgedriver>] [--out <dir>]
import { strict as assert } from 'node:assert'

import { runApp, step, text, texts, WATCH } from './kit.mjs'
import { screen } from './screen.mjs'
import { sleep, until } from './webdriver.mjs'

// experimental, so it is in the sidebar only after Settings turns it on (components/app/pages.ts)
const HIDDEN = ['papers']

async function pages(s) {
  const { press, see, one, button } = screen(s)
  const theme = () => s.run('return document.documentElement.dataset.theme')
  const drawn = () => until('the page', () => s.run('return document.getElementById("root")?.childElementCount > 0'))
  const sidebar = () => one('the sidebar', button(text('app.sidebar.pages.clusters')), 60_000)

  await step('the first screen: a theme is picked and shows right away', async () => {
    await drawn()
    await s.click(await one('Dark', `//button[starts-with(normalize-space(), '${text('app.settings.themes.dark')}')]`))
    await until('the dark theme', async () => (await theme()) === 'dark')
    await press(text('common.continue'))
  })
  await step('the clusters are skipped', async () => {
    await press(text('app.welcome.without'))
    await sidebar()
    await s.run(WATCH)
  })
  for (const [id, name] of Object.entries(texts('app.sidebar.pages')).filter(([id]) => !HIDDEN.includes(id))) {
    await step(`the page ${id} opens`, async () => {
      await press(name)
      await one(`the title ${name}`, `//header//*[normalize-space()='${name}']`)
    })
  }
  await step('every part of Settings opens', async () => {
    await press(text('app.sidebar.settings'))
    for (const name of Object.values(texts('app.settings.pages'))) {
      await press(name)
      await sleep(300)
    }
    await see(text('app.settings.title'))
  })
  await step('no page errors while the checks ran', async () => {
    await sleep(2_000)
    assert.deepEqual(await s.run('return window.__e2eErrors'), [])
  })
  await step('the window loads again: no welcome, and the same theme', async () => {
    await s.run('delete window.__e2eErrors; location.reload()')
    await until('the new page', async () => (await s.run('return document.readyState')) === 'complete')
    await sidebar()
    assert.equal(await theme(), 'dark')
  })
}

runApp(pages)
