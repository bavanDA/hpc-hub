import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, it, vi } from 'vitest'

vi.stubGlobal('window', { addEventListener: () => {}, matchMedia: () => ({ matches: false, addEventListener: () => {} }) })
vi.stubGlobal('document', { documentElement: { dataset: {}, style: { setProperty: () => {} } }, addEventListener: () => {} })
vi.mock('../../../rpc', () => ({ call: () => new Promise(() => {}), on: () => () => {}, notify: () => {} }))
vi.mock('../../../nav', () => ({ useGo: () => () => {} }))
vi.mock('../../clusters/store', () => ({ clusterLabel: (id: string) => id }))
// a render on its own has no store to follow: the state as it is
vi.mock('./store', async (real) => {
  const store = await real<typeof import('./store')>()
  return { ...store, useStore: store.getStore }
})

const { BringBackBanners } = await import('./Notes')
const { resetStore, setStore } = await import('./store')
const shown = (cluster: string | null) => renderToStaticMarkup(<BringBackBanners cluster={cluster} />)

beforeEach(resetStore)

// 2027-01-01: the note about the tabs kept on one cluster stayed over a chat on another server
it('has the note about kept tabs over the tabs of their own cluster only', () => {
  setStore({ elsewhere: { one: true } })
  expect(shown('one')).toContain('They are kept on one')
  expect(shown('two')).toBe('')
  expect(shown('')).toBe('')  // no tab open
  expect(shown(null)).toContain('They are kept on one')  // the phone's page, with every cluster
})
