// A server you added without Slurm: Jobs, Usage, Backup and Schedules say so instead of asking to connect or reading
// Slurm, and the card shows no node, no Get one and no VS Code (its job needs Slurm).
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import card from '../ClusterCard.tsx?raw'
import backup from '../../pages/Backup.tsx?raw'
import jobs from '../../pages/Jobs.tsx?raw'
import schedules from '../../pages/Schedules.tsx?raw'
import usage from '../../pages/Usage.tsx?raw'
import { t } from '../../i18n'
import nodeFirst from './nodeFirst.ts?raw'
import { NoSlurm } from './NoSlurm'

const went: unknown[][] = []
vi.mock('../../nav', () => ({ useGo: () => (...args: unknown[]) => { went.push(args) } }))

type El = ReactElement<Record<string, unknown>>

function draw(node: ReactNode): ReactNode {
  if (Array.isArray(node)) return node.map(draw)
  if (!isValidElement(node)) return node
  const el = node as El
  if (typeof el.type === 'function') return draw((el.type as (p: unknown) => ReactNode)(el.props))
  const props: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(el.props)) props[k] = isValidElement(v) || Array.isArray(v) ? draw(v as ReactNode) : v
  return { ...el, props } as El
}

function words(node: unknown): string[] {
  if (typeof node === 'string' || typeof node === 'number') return [String(node)]
  if (Array.isArray(node)) return node.flatMap(words)
  if (!isValidElement(node)) return []
  return Object.entries((node as El).props).flatMap(([k, v]) => (k === 'children' || isValidElement(v) ? words(v) : []))
}

function buttons(node: unknown): El[] {
  if (Array.isArray(node)) return node.flatMap(buttons)
  if (!isValidElement(node)) return []
  const el = node as El
  return [...(el.type === 'button' ? [el] : []), ...Object.values(el.props).flatMap(buttons)]
}

describe('the No Slurm page', () => {
  const tree = draw(NoSlurm({ cluster: { id: 'srv-lab-server', name: 'Lab server' } }))
  it('says the server has no Slurm and what works there', () => {
    const text = words(tree).join(' ')
    expect(text).toContain('Lab server has no Slurm')
    expect(text).toContain(t('clusters.server.noSlurmText', { name: 'Lab server' }))
    expect(text).not.toContain(t('clusters.notConnected.connect'))
  })
  it('opens a Terminal on the server', () => {
    const [terminal] = buttons(tree)
    ;(terminal.props.onClick as () => void)()
    expect(went).toEqual([['terminals', { cluster: 'srv-lab-server', new: '1' }]])
  })
})

describe('pages that need Slurm', () => {
  it.each([['Jobs', jobs], ['Usage', usage], ['Backup', backup], ['Schedules', schedules]])(
    '%s shows No Slurm for a server without it, before Not connected', (_, src) => {
      expect(src).toContain("import { noSlurm } from '../components/clusters/server'")
      expect(src).toMatch(/<NoSlurm cluster=\{(cluster|active)\} \/>/)
      expect(src.indexOf('<NoSlurm')).toBeLessThan(src.indexOf('<NotConnected'))
    })
  it('Jobs, Usage and Schedules read nothing from a server without Slurm', () => {
    expect(jobs).toContain("connected && !bare)")
    expect(schedules).toContain('useSchedules(cluster, connected && !bare)')
    expect(usage).toContain("const id = !all && connected && cluster && !bare ? cluster.id : ''")
    expect(usage).toContain('clusters.filter((c) => !noSlurm(c, sessions[c.id]))')
  })
  it('work that asks for a node first runs straight away there', () => {
    expect(nodeFirst).toContain('s.node || noSlurm(c, s)) return run()')
  })
})

describe('the card of a server', () => {
  it('shows a Server label and the machine line, never the address', () => {
    expect(card).not.toContain('c.host')
    expect(card).toContain("{t('clusters.server.label')}")
    expect(card).toContain('{machineLine(c.machine, !bare)}')
  })
  it('has no node row and no VS Code without Slurm', () => {
    expect(card).toContain('{!bare && <><div className="flex items-center gap-2.5 text-base">')
    expect(card).toContain('{!bare && <ClusterAction icon={Code} label="VS Code"')
  })
  it('its menu has Remove server, asked first, and no Connect phone', () => {
    expect(card).toContain("server ? [{ label: t('clusters.server.remove'), icon: Trash2, danger: true, onClick: () => setOpen('remove') }]")
    expect(card).toContain("call('servers.remove', { cluster: c.id })")
    expect(card).toContain("{open === 'remove' && <ConfirmDialog title={t('clusters.server.removeTitle', { name: c.name })} danger")
  })
})
