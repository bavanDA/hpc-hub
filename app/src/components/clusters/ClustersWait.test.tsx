// A page of one cluster when you use none: it says so. It showed its spinner for good.
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it, vi } from 'vitest'

import { t } from '../../i18n'
import { ClustersWait } from './ClustersWait'

// its own window and state: not what this is about
vi.mock('../report/ReportLink', () => ({ ReportLink: () => null }))

const pages = import.meta.glob('../../pages/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const drawn = (clusters: [] | null, error?: string) =>
  renderToStaticMarkup(<ClustersWait clusters={clusters} error={error} />)

it('says that there is no cluster, with a way to add one', () => {
  expect(drawn([])).toContain(t('clusters.none.title'))
  expect(drawn([])).toContain(t('clusters.notConnected.openClusters'))
})
it('waits while the list is on its way', () => expect(drawn(null)).not.toContain(t('clusters.none.title')))
it.each(['Backup', 'Files', 'Jobs', 'Permissions', 'Schedules', 'Skills', 'Usage'])('%s uses it', (page) => {
  expect(pages[`../../pages/${page}.tsx`]).toContain('<ClustersWait clusters={clusters}')
})
it('says why the list could not be loaded', () => expect(drawn(null, 'no answer')).toContain('no answer'))
it.each(['Permissions', 'Schedules', 'Skills'])('%s, which has no other place for that error, passes it on', (page) => {
  expect(pages[`../../pages/${page}.tsx`]).toContain('error={clustersError}')
})
