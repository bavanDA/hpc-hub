// People on a server, in the real app from a first start: a key is made, the server is added with it, and a person is
// added, locked, given sudo and removed. After each step the server itself is looked at. The server is a container of
// this test's own on 127.0.0.1 (tests/people/image, made-up people), never a real one. It changes the app's settings,
// so it runs only in a home of its own: bash app/e2e/linux.sh people (.github/workflows/e2e-desktop.yml).
import { strict as assert } from 'node:assert'
import { execFileSync, spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { ask, ownHome, ROOT, runApp, step, text, WATCH } from './kit.mjs'
import { screen } from './screen.mjs'
import { sleep, until } from './webdriver.mjs'

const HOST = '127.0.0.1'
const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8', timeout: 600_000 }).trim()

const image = 'hpchub-people:debian'
docker('build', '-q', '-t', image, '--build-arg', 'SYSTEM=debian', join(ROOT, 'tests/people/image'))
const box = docker('run', '-d', '--rm', '--init', '--memory', '512m', '--cap-add', 'AUDIT_WRITE', '-p', `${HOST}::22`, image)
process.on('exit', () => spawnSync('docker', ['stop', '-t', '1', box]))
const [address, port] = docker('port', box, '22/tcp').split('\n')[0].split(':')
assert.equal(address, HOST, 'the server must be on this computer only')

/** command as root on the server, outside the app: what is really there. */
const there = (command) => docker('exec', box, 'sh', '-c', command)

const keys = mkdtempSync(join(tmpdir(), 'people-'))
/** A person's own key, made on "their" computer: its public line. */
function keyOf(user) {
  execFileSync('ssh-keygen', ['-q', '-t', 'ed25519', '-N', '', '-C', `${user}@laptop`, '-f', join(keys, user)])
  return readFileSync(join(keys, `${user}.pub`), 'utf8').trim()
}
/** user signs in with their key, without the app. */
const signsIn = (user) => spawnSync('ssh', ['-F', 'none', '-i', join(keys, user), '-o', 'IdentitiesOnly=yes', '-o',
  'IdentityAgent=none', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
  '-p', port, '-l', user, HOST, 'id', '-un'], { encoding: 'utf8', timeout: 30_000 }).stdout.trim() === user

async function people(s) {
  const { press, fill, see, one, button } = screen(s)
  const P = (key) => text(`clusters.people.${key}`)
  const paste = async (line) => s.type(await one('the key', '//textarea'), line)
  const state = (user, word) => one(`${user}: ${word}`, `//tr[td[normalize-space()='${user}']][contains(., '${word}')]`)
  const openPeople = async () => {
    await press(text('clusters.card.moreLabel').replace('{name}', 'Lab server'))
    await s.click(await one('People', `//*[@role='menuitem'][normalize-space()='${P('menu')}']`))
  }

  await step('the first start, without a cluster', async () => {
    await until('the page', () => s.run('return document.getElementById("root")?.childElementCount > 0'))
    await ownHome(s)
    await press(text('common.continue'))
    await press(text('app.welcome.without'))
    await one('the sidebar', button(text('app.sidebar.pages.clusters')), 60_000)
    await s.run(WATCH)
  })
  await step('Join a server makes a key and shows its public line', async () => {
    await press(text('clusters.join.open'))
    await press(text('clusters.join.make'))
    const line = await until('the key', () => s.run('return document.querySelector("[role=dialog] code")?.textContent'))
    assert.match(line, /^ssh-ed25519 AAAA\S+( .*)?$/)
    there(`mkdir -p /home/jdoe/.ssh && echo '${line}' > /home/jdoe/.ssh/authorized_keys && chown -R jdoe /home/jdoe/.ssh`)
    await press(text('common.done'))
  })
  await step('the server is added and connects', async () => {
    await press(text('clusters.addServer.open'))
    await fill(text('clusters.addServer.name'), 'Lab server')
    await fill(text('clusters.addServer.address'), HOST)
    await fill(text('clusters.addServer.user'), 'jdoe')
    await fill(text('clusters.addServer.port'), `\uE010\uE003\uE003${port}`)  // End, then the 22 goes
    await press(text('clusters.addServer.add'))
    await see(there('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub').split(' ')[1], 30_000)  // its key is new here
    await press(text('clusters.addServer.trust.yes'))
    await press(text('clusters.card.connect'), 60_000)
    await see(text('clusters.card.status.connected'), 60_000)
    const { result } = await ask(s, 'clusters.list')
    assert.deepEqual(result.filter((c) => c.kind === 'server').map((c) => c.host), [HOST])
  })
  await step('People lists who is on it', async () => {
    await openPeople()
    await state('jdoe', P('you'))
    await state('ndoe', 'Nora Doe')
  })
  await step('a person is added with their key, and signs in with it', async () => {
    await press(P('add'))
    await fill(P('name'), 'Kim Park')  // the user name follows: kpark
    await paste(keyOf('kpark'))
    await press(P('addPerson'))
    await see(text('backend.people.done.added').replace('{user}', 'kpark'), 60_000)
    await state('kpark', P('active'))
    assert.equal(there('stat -c "%U %a" /home/kpark'), 'kpark 700')
    assert.ok(signsIn('kpark'))
  })
  await step('locked: no sign-in, the files stay; unlocked: in again', async () => {
    await until('no program of theirs', () => there('pgrep -u kpark || echo none') === 'none')
    await press(P('lock'))  // the last row's: kpark is the newest account
    await state('kpark', P('unlock'))
    assert.ok(!signsIn('kpark') && there('test -d /home/kpark && echo there') === 'there')
    await press(P('unlock'))
    await state('kpark', P('active'))
    await until('the sign-in', () => signsIn('kpark'))
  })
  await step('sudo asks first, is given, and is taken away', async () => {
    const box = `//input[@aria-label='${P('sudoFor').replace('{user}', 'kpark')}']`
    await s.click(await one('the sudo box', box))
    await see(P('sudoTitle').replace('{user}', 'kpark'))
    assert.ok(!there('id -nG kpark').includes('sudo'))
    await press(P('sudoGive'))
    await until('the group', () => there('id -nG kpark').split(' ').includes('sudo'))
    await s.click(await one('the box again', `${box}[not(@disabled)]`))
    await until('no group', () => there('id -nG kpark') === 'kpark')
  })
  await step('removed with their home folder', async () => {
    await until('no program of theirs', () => there('pgrep -u kpark || echo none') === 'none')
    await one('the list at rest', `//tr[td[normalize-space()='kpark']]//button[not(@disabled)]`)
    await press(text('common.remove'))
    await see(P('removeTitle').replace('{user}', 'kpark'))
    await s.click(await one('the home folder box', `//label[contains(., '${P('removeHome')}')]//input`))
    await see('/home/kpark')
    await press(text('common.remove'))  // the question's own, drawn last
    await see(text('backend.people.done.removedHome').replace('{user}', 'kpark'), 60_000)
    assert.equal(there('getent passwd kpark || ls -d /home/kpark 2>/dev/null || echo gone'), 'gone')
  })
  await step('a home folder with files of others is kept, and the window offers to remove only the person', async () => {
    there('useradd -m lee && echo x > /home/lee/notes && chown ndoe /home/lee/notes')
    await press(text('common.refresh'))
    await one('lee', `//tr[td[normalize-space()='lee']]//button[not(@disabled)]`)
    await press(text('common.remove'))  // the last row's
    await see(P('removeTitle').replace('{user}', 'lee'))
    await s.click(await one('the home folder box', `//label[contains(., '${P('removeHome')}')]//input`))
    await press(text('common.remove'))
    await see('such as /home/lee/notes', 60_000)
    assert.equal(there('id -un lee && cat /home/lee/notes'), 'lee\nx')
    await press(P('add'))  // the offer goes with its words
    await one('the form', `//*[normalize-space()='${P('addPerson')}']`)
    const offer = P('removeKeep').replace('{user}', 'lee')
    const shown = () => s.run(`return document.body.innerText.includes(${JSON.stringify(offer)})`)
    assert.equal(await shown(), false)
    await press(text('common.cancel'))
    assert.equal(await shown(), false)
    await press(text('common.remove'))
    await s.click(await one('the home folder box again', `//label[contains(., '${P('removeHome')}')]//input`))
    await press(text('common.remove'))
    await see('such as /home/lee/notes', 60_000)
    await press(offer)
    await see(text('backend.people.done.removed').replace('{user}', 'lee'), 60_000)
    assert.equal(there('getent passwd lee || cat /home/lee/notes'), 'x')
  })
  await step('sudo asks for a password: typed in the Terminal tab, and Refresh shows the person', async () => {
    there("echo 'jdoe:pw' | chpasswd && rm /etc/sudoers.d/jdoe")
    await press(P('add'))
    await fill(P('name'), 'Sam Lee')
    await paste(keyOf('slee'))
    await press(P('addPerson'))
    const typed = await one('the terminal', "//textarea[contains(@class, 'xterm-helper-textarea')]", 60_000)
    await until('sudo to ask', () => there('pgrep -x sudo || true') !== '')
    await sleep(1_000)
    await s.type(typed, 'pw\n')
    await until('the account', () => there('getent passwd slee || true').includes('Sam Lee'))
    await press(text('app.sidebar.pages.clusters'))
    await see(P('terminal'))
    await press(text('common.refresh'))
    await state('slee', P('active'))
    assert.ok(signsIn('slee'))
  })
  await step('no page errors while the checks ran', async () => {
    await sleep(2_000)
    assert.deepEqual(await s.run('return window.__e2eErrors'), [])
  })
}

runApp(people)
