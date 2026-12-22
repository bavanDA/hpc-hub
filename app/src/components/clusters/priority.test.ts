import { describe, expect, it } from 'vitest'

import { t } from '../../i18n'
import footer from '../app/FooterLine.tsx?raw'
import card from '../ClusterCard.tsx?raw'
import fields from './node/NodeFields.tsx?raw'
import { groupName, priorityName, queueText } from './priority'
import phoneCard from '../../../../mobile/src/parts/ClusterCard.tsx?raw'

describe('priorityName', () => {
  it.each([
    [undefined, 'Default'],
    ['', 'Default'],
    ['low', 'Low'],
    ['high_mygroup', 'High (mygroup)'],
    ['gpu_debug', 'Gpu debug'],
  ])('%s -> %s', (qos, want) => expect(priorityName(qos)).toBe(want))
})

describe('groupName', () => {
  it('marks the default group', () => expect(groupName('mygroup', 'mygroup')).toBe('mygroup (default)'))
  it('falls back to the default group', () => expect(groupName('', 'mygroup')).toBe('mygroup (default)'))
  it('says Default with nothing known', () => expect(groupName()).toBe('Default'))
  it('keeps another group as it is', () => expect(groupName('other', 'mygroup')).toBe('other'))
})

describe('queueText', () => {
  it('joins the queue and its priority', () => expect(queueText('general', 'low')).toBe('general, Low'))
  it('skips a priority named like its queue', () => expect(queueText('debug', 'debug')).toBe('debug'))
  it('says Default for neither', () => expect(queueText()).toBe('Default'))
})

describe('the node window names the priority Slurm gives you', () => {
  it('shows the default queue and priority by name, not "Default"', async () => {
    expect(fields).toContain('queueText(p.partition || limits?.default_partition, p.qos || limits?.default_qos)')
    expect(queueText('general', 'standard')).toBe('general, Standard')
  })
})

describe("the cluster card's ⋮ menu", () => {
  it('has Release node beside Disconnect, both red, and no Compute node item', async () => {
    expect(card).not.toContain("label: 'Compute node'")
    expect(card).toMatch(/t\('clusters\.card\.releaseNode'\) : t\('clusters\.card\.stopUsingNode'\), icon: Power, danger: true,[\s\S]{0,200}label: t\('clusters\.card\.disconnect'\)/)
    expect([t('clusters.card.releaseNode'), t('clusters.card.stopUsingNode'), t('clusters.card.disconnect')])
      .toEqual(['Release node', 'Stop using this node', 'Disconnect'])
  })
  it('the phone has them too, its words from the text file', async () => {
    expect(phoneCard).not.toMatch(/label: t\('phone\.clusters\.card\.computeNode'/)
    expect(phoneCard).toMatch(/'phone\.clusters\.card\.releaseNode' : 'phone\.clusters\.card\.stopUsingNode'\),\s+icon: Power, danger: true,[\s\S]{0,200}label: t\('phone\.clusters\.card\.disconnect'\)/)
    expect([t('phone.clusters.card.releaseNode'), t('phone.clusters.card.stopUsingNode'),
      t('phone.clusters.card.disconnect')]).toEqual(['Release node', 'Stop using this node', 'Disconnect'])
  })
})

describe("the sidebar's cluster rows", () => {
  it('right click offers Release node and Disconnect, red, with the card’s confirms', async () => {
    expect(footer).toContain('onContextMenu=')
    expect(footer).toMatch(/s\.owned \? t\('app\.footer\.release'\) : t\('app\.footer\.stopUsing'\), danger: true/)
    expect(footer).toMatch(/label: t\('app\.footer\.disconnect'\), danger: true/)
    expect(footer).toContain("ConfirmDialog title={t('app.footer.releaseAsk', { node: s.node ?? '' })} danger")
    expect([t('app.footer.release'), t('app.footer.stopUsing'), t('app.footer.disconnect')])
      .toEqual(['Release node', 'Stop using this node', 'Disconnect'])
    expect(t('app.footer.releaseAsk', { node: 'n0042' })).toBe('Release node n0042?')
    expect(t('app.footer.disconnectText', { node: 'n0042' })).toContain('keeps running, with your terminals and agents')
  })
})
