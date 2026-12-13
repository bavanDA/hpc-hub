// Change cap on the board: what goes to multirun.cap.
import { describe, expect, it, vi } from 'vitest'

import { call } from '../../rpc'
import { setCap } from './cap'

vi.mock('../../rpc', () => ({ call: vi.fn(() => Promise.resolve({})) }))

describe('Change cap', () => {
  const where = { cluster: 'wulver', folder: '/home/jdoe/thesis', run: 'r3fa91c' }
  it('sends the run, the capped cluster and the new cap', async () => {
    await setCap(where, 'yale', 2000)
    expect(call).toHaveBeenLastCalledWith('multirun.cap',
      { cluster: 'wulver', folder: '/home/jdoe/thesis', run: 'r3fa91c', cid: 'yale', cap: 2000 })
  })
  it('sends null for no cap', async () => {
    await setCap(where, 'wulver', null)
    expect(call).toHaveBeenLastCalledWith('multirun.cap', { ...where, cid: 'wulver', cap: null })
  })
})
