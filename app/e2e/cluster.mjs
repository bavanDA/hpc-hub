// The real app on a real cluster, end to end: past the welcome, signed in with a password and Duo, then the work people
// do every day: a folder, a terminal, a job and a compute node. The cluster is tests/cluster's (real Slurm and sshd in
// containers, made-up people, a stand-in for Duo), so no real login is used. What the window shows is compared with
// what the cluster itself says. The fake cluster must be up. Run from the repository's root:
//   node app/e2e/cluster.mjs --app <built app> --driver <tauri-driver> [--out <dir>]
import { strict as assert } from 'node:assert'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'

import { ask, ROOT, runApp, step, text, WATCH } from './kit.mjs'
import { sleep, until } from './webdriver.mjs'

const PORT = Number(process.env.HPCHUB_FC_PORT ?? 2222)
const USER = 'jdoe'
const PASSWORD = 'pw'  // tests/cluster/image/Dockerfile: every made-up person's

/** command on the cluster's login node as USER, outside the app: what really happened there. */
const there = (command) => execFileSync('docker', ['compose', '-f', join(ROOT, 'tests/cluster/compose.yml'), '-p',
  'hpchub-fake-cluster', 'exec', '-T', '-u', USER, 'login', 'bash', '-lc', command],
{ encoding: 'utf8', timeout: 60_000 }).trim()

/** Wulver as the app ships it, but at the fake cluster's address, with no VPN and no node asked for by itself. */
const FAKE = { host: '127.0.0.1', port: PORT, vpn: { enabled: false }, request_node_on_connect: false,
  profile: { cpus: 1, mem_gb: 1, time: '00:10:00' } }

const quoted = (s) => (s.includes("'") ? `"${s}"` : `'${s}'`)

// the innermost element with these words
const has = (words) => {
  const it = `contains(normalize-space(.), ${quoted(words)})`
  return `//body//*[not(self::script or self::style)][${it}][not(*[${it}])]`
}

const LAST_DRAWN = `
  const all = document.evaluate(arguments[0], document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null)
  for (let i = all.snapshotLength - 1; i >= 0; i--) {
    const box = all.snapshotItem(i).getBoundingClientRect()
    if (box.width > 0 && box.height > 0) return all.snapshotItem(i)
  }
  return null`

function screen(s) {
  /** The last one that is drawn (a window opened over the page comes last), once it is there. */
  const one = (what, xpath, ms = 15_000) => until(what, async () => {
    const e = await s.run(LAST_DRAWN, xpath)
    return e && Object.values(e)[0]
  }, ms)
  const button = (name) =>
    `//button[not(@disabled) and (normalize-space()=${quoted(name)} or @aria-label=${quoted(name)})]`
  const field = (label) =>
    `//label[.//span[normalize-space()=${quoted(label)}]]//input | //input[@aria-label=${quoted(label)}]`
  return {
    press: async (name, ms) => s.click(await one(`the button "${name}"`, button(name), ms)),
    fill: async (label, value) => s.type(await one(`the field "${label}"`, field(label)), value),
    see: (words, ms) => one(`"${words}" on the screen`, has(words), ms),
    one,
    button,
  }
}

async function work(s) {
  const { press, fill, see, one, button } = screen(s)
  const page = (name) => press(text(`app.sidebar.pages.${name}`))

  await step('the app has the fake cluster\'s address, never the real one', async () => {
    await until('the page', () => s.run('return document.getElementById("root")?.childElementCount > 0'))
    // saved while the welcome is open, as Settings does: a settings file from before would be no first start
    const saved = await ask(s, 'cluster_settings.save', { cluster: 'wulver', changes: FAKE })
    assert.ok(saved.result, `the settings were not saved: ${JSON.stringify(saved)}`)
    const { host, port, vpn } = saved.result
    assert.deepEqual({ host, port, vpn: vpn.enabled }, { host: '127.0.0.1', port: PORT, vpn: false })
  })
  await step('the welcome: Wulver is picked', async () => {
    await until('the page', () => s.run('return document.getElementById("root")?.childElementCount > 0'))
    await press(text('common.continue'))
    await s.click(await one('the Wulver card', "//button[@aria-pressed][contains(., 'Wulver')]"))
    await press(text('common.continue'))
  })
  await step('the user name is asked and kept', async () => {
    await fill('UCID', USER)
    await press(text('clusters.login.continue'))
  })
  await step('Connect asks for the password, Duo approves, and the cluster is connected', async () => {
    // the page loads again after the welcome: its errors are watched from here, the ones before are in the log
    await one('Connect', button(text('clusters.card.connect')), 60_000)
    await s.run(WATCH)
    await press(text('clusters.card.connect'))
    await fill(text('clusters.question.answer'), PASSWORD)
    await press(text('clusters.question.send'))
    await see(text('clusters.card.status.connected'), 90_000)
  })
  await step('Files makes a folder, and it is on the cluster', async () => {
    await page('files')
    await see('.bashrc', 30_000)  // the home folder's list
    await press(text('code.files.pathBar.newFolder'))
    await s.type(await one('the name', "//div[@role='dialog']//input"), 'made-by-e2e')
    await press(text('code.files.ops.create'))
    await see('made-by-e2e')
    assert.equal(there('test -d ~/made-by-e2e && echo yes'), 'yes')
  })
  await step('a terminal runs what is typed', async () => {
    await page('terminals')
    await press(text('terminals.newTerminal.title'))
    await press(text('terminals.newTerminal.open'))
    const keys = await one('the terminal', "//textarea[contains(@class, 'xterm-helper-textarea')]", 60_000)
    await sleep(3_000)  // the shell's prompt: what is typed before it is up to tmux
    await s.type(keys, 'echo $((6*7)) > ~/made-by-e2e/answer\n')
    await until('the answer on the cluster', () => there('cat ~/made-by-e2e/answer 2>/dev/null; true') === '42')
  })
  await step('Jobs shows a job of the cluster', async () => {
    // from the home folder: the job's output file goes where it was submitted
    const id = there("cd ~ && sbatch --parsable -J e2e-job --qos=low --mem=100M -t 5 --wrap='sleep 200'").split(';')[0]
    const state = () => there(`squeue -h -t all -j ${id} -o %T`)
    await until('the job to run', () => state() === 'RUNNING')
    await page('jobs')
    await see('e2e-job', 60_000)
    assert.equal(state(), 'RUNNING')
    there(`scancel ${id}`)
  })
  await step('a compute node is asked for, runs, and is released', async () => {
    await page('clusters')
    await press(text('clusters.card.getOne'))
    await press('Get node')
    await see('On node c', 120_000)
    assert.match(there(`squeue -h -u ${USER} -t RUNNING -o %N`), /^c[12]$/m)
    await press(text('clusters.card.moreLabel').replace('{name}', 'Wulver'))
    await press(text('clusters.card.releaseNode'))
    await see(text('clusters.card.releaseStops'))  // the question, with a button of the same name
    await press(text('clusters.card.releaseNode'))
    await until('the job to end', () => there(`squeue -h -u ${USER} -t PENDING,RUNNING -o %i`) === '')
  })
  await step('no page errors while the checks ran', async () => {
    await sleep(2_000)
    assert.deepEqual(await s.run('return window.__e2eErrors'), [])
  })
}

runApp(work)
