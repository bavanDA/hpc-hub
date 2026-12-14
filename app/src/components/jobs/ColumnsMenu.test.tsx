// 2026-12-12: "in the tab of jobs, we should be able to control what columns are shown, like checkbox"
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en, t } from '../../i18n'
import { COLUMNS } from './columns'
import type { SortKey } from './format'
import { JobTable } from './JobTable'
import type { Job } from '../../types/jobs'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))

const job: Job = {
  job_id: '812345', name: 'train', user: 'jdoe', partition: 'gpu', state: 'RUNNING', elapsed: '1:00:00',
  limit: '4:00:00', cpus: '8', mem: '64G', where: 'n0042', qos: '', billing: 8, factor: 1, gpu: '', from_app: false,
  su_spent: 8, su_max: 32, su: '8.0 / 32', seconds: 3600, limit_seconds: 14_400, elapsed_text: '1 h', limit_text: '4 h',
  reason: '', qos_shown: '', cancellable: false,
}
const noop = () => {}
const table = (hidden: Set<SortKey>) => renderToStaticMarkup(<JobTable jobs={[job]} showUser
  hidden={hidden} sort={{ key: 'id', desc: true }} onSort={noop} onOpen={noop} onCancel={noop}
  picked={new Set()} onPick={noop} />)

describe('the Jobs table', () => {
  it('shows every column until some are hidden', () => {
    const out = table(new Set())
    for (const c of COLUMNS) expect(out).toContain(`>${t(c.title)}<`)
    expect(out).toContain('n0042')
  })

  // 2026-12-14: "there is hour (su) in columns of jobs that can be added or deleted, but I don't see that column":
  // the narrower columns also went under a container width; now the tick is the only say
  it('shows a ticked column whatever the width of the window', async () => {
    const columns = (await import('./columns.ts?raw')).default
    expect(columns).not.toContain('hide:')
    expect(columns).not.toContain('@max-[')
    expect(table(new Set()).split('<tbody')[0]).not.toContain('@max-[')  // the headings; a cell may still wrap
  })

  it('leaves out the hidden ones, heading and cells', () => {
    const out = table(new Set(['where', 'su']))
    expect(out).not.toContain(`>${en.clusters.jobs.columns.where}<`)
    expect(out).not.toContain('n0042')
    expect(out).not.toContain('8.0 / 32')
    expect(out).toContain(`>${en.clusters.jobs.columns.state}<`)
  })
})

describe('the Columns button', () => {
  it('lists a tick box per column, the hidden ones unticked, the name always ticked', async () => {
    const { ColumnsMenu } = await import('./ColumnsMenu')
    const src = (await import('./ColumnsMenu.tsx?raw')).default
    // closed: the button alone
    const closed = renderToStaticMarkup(<ColumnsMenu hidden={new Set(['su'])} showUser onToggle={noop} />)
    expect(closed).toContain(`aria-label="${en.clusters.jobs.page.columns}"`)
    expect(closed).not.toContain('type="checkbox"')
    // 2026-12-12, tried: in My jobs the User box changed nothing, as that view has no User column (JobTable)
    expect(src).toContain("  const items = COLUMNS.filter((c) => c.key !== 'user' || showUser)")
    // the list, as the button opens it (the markup of the open state, drawn by hand from the same parts)
    expect(src).toContain(".map((c) => ({ key: c.key, title: t(c.title), always: c.key === ALWAYS }))")
    const menu = (await import('../ui/PickMenu.tsx?raw')).default  // the popover, shared with Usage's Queues list
    expect(menu).toContain("<Tick label={i.title} checked={!hidden.has(i.key)} onChange={() => onToggle(i.key)} />")
    expect(menu).toContain('<input type="checkbox" checked disabled aria-label={i.title}')
  })
})
