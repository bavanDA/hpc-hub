// A page of one cluster when you use none: it says so. It showed its spinner for good.
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'

import { t } from '../../i18n'
import { ClustersWait } from './ClustersWait'

const pages = import.meta.glob('../../pages/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const drawn = (clusters: [] | null) => renderToStaticMarkup(<ClustersWait clusters={clusters} />)

it('says that there is no cluster, with a way to add one', () => {
  expect(drawn([])).toContain(t('clusters.none.title'))
  expect(drawn([])).toContain(t('clusters.notConnected.openClusters'))
})
it('waits while the list is on its way', () => expect(drawn(null)).not.toContain(t('clusters.none.title')))
it.each(['Backup', 'Files', 'Jobs', 'Permissions', 'Schedules', 'Skills', 'Usage'])('%s uses it', (page) => {
  expect(pages[`../../pages/${page}.tsx`]).toContain('<ClustersWait clusters={clusters}')
})
