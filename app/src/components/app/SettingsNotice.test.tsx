// The note about a damaged settings file: what the backend says, on the desktop and the phone, until you close it.
import type { ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import desktop from '../../main.tsx?raw'
import phone from '../../../../mobile/src/main.tsx?raw'
import { t } from '../../i18n'
import { NoticeCard } from './SettingsNotice'

vi.mock('../../rpc', () => ({ call: () => Promise.resolve([]), on: () => () => {} }))

const line = t('backend.settingsFile.restored', { file: 'clusters.toml', kept: '/home/jdoe/clusters.toml.damaged' })

describe('the note about a damaged settings file', () => {
  it('says which file, what was done and where the damaged one is', () => {
    const html = renderToStaticMarkup(<NoticeCard lines={[line]} onClose={() => {}} />)
    expect(html).toContain('clusters.toml was damaged')
    expect(html).toContain('/home/jdoe/clusters.toml.damaged')
    expect(html).toContain('role="alert"')
    expect(html).toContain('flex-wrap')  // on a phone the button goes under the text
  })

  it('shows nothing when there is nothing to say', () => {
    expect(renderToStaticMarkup(<NoticeCard lines={[]} onClose={() => {}} />)).toBe('')
  })

  it('closes with OK', () => {
    const onClose = vi.fn()
    const card = NoticeCard({ lines: [line], onClose }) as ReactElement<{ children: ReactElement<{ onClick?: () => void }>[] }>
    card.props.children.find((c) => c.props.onClick)!.props.onClick!()
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('is over every screen, on the desktop and the phone', () => {
    expect(desktop).toContain('<SettingsNotice />')
    expect(phone).toContain('<SettingsNotice />')
  })
})
