// A new terminal opens at once: on your compute node when there is one, or always on the login node (Settings,
// Terminals). Read once, then kept up to date by Settings.
import { t } from '../../i18n'
import { call } from '../../rpc'
import { noted } from '../report/recent'
import type { Live } from './data'
import { openNew } from './tabs'

export type Where = 'node' | 'login'
let where: Where = 'node'
export const newTerminalWhere = () => where
export const setNewTerminalWhere = (w: Where) => { where = w }
call<{ new_terminal?: Where }>('preferences.get').then((p) => setNewTerminalWhere(p.new_terminal ?? 'node'))
  .catch(noted('Could not read where new terminals open'))

/** Opens it; its name can be changed later. Answers true when it went to the login node for want of a compute node. */
export async function openTerminal(c: Live, folder = ''): Promise<boolean> {
  const want = newTerminalWhere() === 'node'
  const name = t('terminals.newTerminal.defaultName', { time: new Date().toTimeString().slice(0, 5) })
  await openNew(c.id, { name, node: want && !!c.node, folder: folder || '~', color: '' })
  return want && !c.node
}
