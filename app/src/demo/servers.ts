// Add a server in the browser. ?nodefaultkey: ~/.ssh has no default key. ?newkeythere: ~/.ssh/hpchub_ed25519 is
// there already. ?servertest=not_yet|unreachable: what Check finds whatever the key. Else a key made here isn't on
// the server until Open Terminal ran (servers.copy_key_terminal), and every other key signs in.
import type { Cluster, Machine, MyKey, ServerCheck, ServerKeys } from '../types/clusters'
import { demoAdd, demoClusters, demoRemove, demoServer } from './clusters'

const q = new URLSearchParams(typeof location === 'undefined' ? '' : location.search)
const key = (file: string, tail: string, made_on: string): MyKey => ({ path: `/home/jdoe/.ssh/${file}`, file,
  kind: 'ed25519', made: 1793000000, made_on, public: `ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI${tail} jdoe@laptop` })
const DEFAULT = key('id_ed25519', 'ExampleOnlyNotARealKeyJustForTheDemo', 'Oct 2026')
const MACHINE: Machine = { os: 'Ubuntu 24.04', cores: 32, mem_gb: 125, gpus: ['NVIDIA A100', 'NVIDIA A100'],
  hostname: 'n0042' }

let made: MyKey | null = null
const onServer = new Set<string>()  // keys Open Terminal put on a server: "host key"

const slow = <T>(value: () => T, ms = 900) =>
  new Promise<T>((done, fail) => setTimeout(() => { try { done(value()) } catch (e) { fail(e) } }, ms))

function check({ host, user, key: path }: { host: string; port: number; user: string; key: string }): ServerCheck {
  const forced = q.get('servertest')
  const notYet = forced === 'not_yet' || (!forced && path === made?.path && !onServer.has(`${host} ${path}`))
  if (notYet) return { ok: false, kind: 'wait', reason: 'not_yet', last: '',
    text: `${host} didn't take the key for ${user}: put it there, then press Add server again.` }
  if (forced === 'unreachable') return { ok: false, kind: 'error', reason: 'unreachable', last: '',
    text: `Can't get through to ${host} from this network.` }
  return { ok: true, kind: 'ok', reason: 'ok', last: '', text: 'Signed in.', machine: MACHINE,
    slurm: host.includes('slurm') }
}

const slug = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'server'

function add(p: { name: string; host: string; port: number; user: string; key: string; machine: Machine | null
  slurm: boolean }): Cluster {
  const all = demoClusters()
  if (all.some((c) => c.name === p.name)) throw new Error(`There is a cluster called ${p.name} already.`)
  if (all.some((c) => c.host === p.host && (c.port ?? 22) === p.port)) throw new Error(`${p.host} is on the list already.`)
  let id = `srv-${slug(p.name)}`
  for (let n = 2; all.some((c) => c.id === id); n++) id = `srv-${slug(p.name)}-${n}`
  const c = demoServer({ id, name: p.name, host: p.host, port: p.port, slurm: p.slurm, machine: p.machine })
  demoAdd(c)
  return structuredClone(c)
}

export const answers = {
  'servers.keys': (): ServerKeys => ({ default: q.has('nodefaultkey') ? null : DEFAULT,
    // as the backend lists them: the private key's path and file name (my_key.MyKey), read from its .pub
    keys: [...(q.has('nodefaultkey') ? [] : [{ file: 'id_ed25519', path: '/home/jdoe/.ssh/id_ed25519', kind: 'ed25519' }]),
      { file: 'lab_ed25519', path: '/home/jdoe/.ssh/lab_ed25519', kind: 'ed25519' }],
    new_name: 'hpchub_ed25519', new_exists: q.has('newkeythere') }),
  'servers.make_key': () => slow(() => (made ??= key('hpchub_ed25519', 'ExampleOnlyAKeyMadeForYourServer', 'Dec 2026')), 600),
  'servers.use_key': ({ path }: { path: string }) => slow(() => {
    if (!path.includes('.ssh/')) throw new Error(`${path} isn't an SSH key.`)
    const file = path.split('/').pop() ?? path
    return { ...key(file, 'ExampleOnlyAKeyYouHadBefore', 'Mar 2025'), path }
  }, 300),
  'servers.check': (p: { host: string; port: number; user: string; key: string }) => slow(() => check(p), 1200),
  'servers.copy_key_terminal': ({ host, port, user, key: path }: { host: string; port: number; user: string; key: string }) => {
    onServer.add(`${host} ${path}`)
    return { title: `Key to ${host}`, argv: ['ssh', '-p', String(port), '-o', 'PubkeyAuthentication=no', `${user}@${host}`,
      'mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys'] }
  },
  'servers.add': add,
  'servers.remove': ({ cluster }: { cluster: string }) => { demoRemove(cluster); return { removed: true } },
}
