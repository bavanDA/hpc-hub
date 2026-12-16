// The run tabs as drawn: one board at a time, the going runs as tabs, the done ones in the Done menu, and the yellow
// line for two runs of one project waiting with the same jobs. These tests run without a page: the tabs are read as
// HTML, and the Done menu's items are found in the tree React would draw.
import { isValidElement, type ReactElement, type ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { Board, RunSummary } from '../../types/multirun'
import { Menu, type MenuItem } from '../projects/Menu'
import { RunTabs } from './RunTabs'
import { runKey } from './tabs'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('./RunBoard', () => ({ RunBoard: ({ run }: { run: RunSummary }) => <article data-board={run.id} /> }))

const run = (id: string, project: string, created: number): RunSummary => ({ id, project, cluster: 'wulver',
  cluster_name: 'Wulver', folder: `/home/jdoe/${project}`, created, jobs: 0, clusters: [] })
const board = (cells: string[]): Board => ({
  jobs: cells.map((c, i) => ({ name: `g0${i + 1}`, cells: { wulver: c } })), watchers: {}, notes: [], events: [] })

const older = run('r6e40d2', 'genes', 100)
const newer = run('r7b21c0', 'genes', 300)
const going = run('r2d81f7', 'survey', 250)
const done = run('r1c09aa', 'survey', 200)
const runs = [done, older, going, newer]
const boards = {
  [runKey(older)]: board(['waiting', 'waiting']), [runKey(newer)]: board(['waiting', 'waiting']),
  [runKey(going)]: board(['running', 'running', 'waiting']), [runKey(done)]: board(['failed', 'failed', 'done']),
}

function drawn(picked: string | null = null, onPick: (k: string) => void = () => {}, b: Record<string, Board> = boards) {
  return <RunTabs runs={runs} boards={b} picked={picked} onPick={onPick} onBoard={() => {}} onStop={() => {}} stopping={null} />
}

/** The Done menu in the tree RunTabs would draw. */
function doneMenu(el: ReactElement<Parameters<typeof RunTabs>[0]>): ReactElement<{ groups: MenuItem[][]; trigger: ReactNode }> | null {
  let found: ReactElement | null = null
  const walk = (n: ReactNode): void => {
    if (Array.isArray(n)) { n.forEach(walk); return }
    if (!isValidElement(n)) return
    if (n.type === Menu) found = n
    walk((n.props as { children?: ReactNode }).children)
  }
  walk(RunTabs(el.props))
  return found
}

const tabs = (html: string) => [...html.matchAll(/role="tab" aria-selected="(\w+)"[^>]*>(.*?)<\/button>/g)]
  .map((m) => [m[1], m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()])

describe('Run tabs on the Jobs page', () => {
  it('lists the going runs newest first with their state, and shows the newest one only', () => {
    const html = renderToStaticMarkup(drawn())
    expect(tabs(html)).toEqual([
      ['true', 'genes · r7b21c0 2 waiting'], ['false', 'survey · r2d81f7 2 running'], ['false', 'genes · r6e40d2 2 waiting']])
    expect(html.match(/data-board=/g)).toHaveLength(1)
    expect(html).toContain('data-board="r7b21c0"')
  })

  it('shows the picked run instead', () => {
    const html = renderToStaticMarkup(drawn(runKey(older)))
    expect(html).toContain('data-board="r6e40d2"')
    expect(html.match(/data-board=/g)).toHaveLength(1)
    expect(tabs(html).find(([on]) => on === 'true')?.[1]).toBe('genes · r6e40d2 2 waiting')
  })

  it('folds the finished runs into a Done menu that shows the one you pick', () => {
    const onPick = vi.fn()
    const menu = doneMenu(drawn(null, onPick))
    expect(renderToStaticMarkup(<>{menu?.props.trigger}</>)).toContain('Done (1)')
    expect(menu?.props.groups[0].map((i) => i.label)).toEqual(['survey · r1c09aa · 2 failed'])
    menu?.props.groups[0][0].onClick()
    expect(onPick).toHaveBeenCalledWith(runKey(done))
    expect(renderToStaticMarkup(drawn(runKey(done)))).toContain('data-board="r1c09aa"')
    expect(tabs(renderToStaticMarkup(drawn())).map(([, text]) => text)).not.toContain('survey · r1c09aa 2 failed')
  })

  it('has no Done menu while every run is going', () => {
    expect(doneMenu(drawn(null, () => {}, { ...boards, [runKey(done)]: board(['waiting']) }))).toBeNull()
  })

  it('warns when two runs of one project wait with the same jobs, and only then', () => {
    expect(renderToStaticMarkup(drawn())).toContain('genes has 2 runs waiting with the same jobs. Each would run them.')
    expect(renderToStaticMarkup(drawn())).toContain('Stop the older one')
    const html = renderToStaticMarkup(drawn(null, () => {}, { ...boards, [runKey(older)]: board(['done', 'done']) }))
    expect(html).not.toContain('same jobs')
  })
})
