import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { PathBar } from './PathBar'

const none = () => {}
const bar = (path: string) => renderToStaticMarkup(<PathBar path={path} connected loading={!path} places={[]} count={null}
  preview={false} onGo={none} onUp={none} onRefresh={none} onNewFolder={none} onUpload={none} onPreview={none} />)
const newFolder = (html: string) => html.match(/<button[^>]*aria-label="New folder"[^>]*>/)?.[0] ?? ''

describe('New folder', () => {
  // the real-app test pressed it before the first list came, and nothing happened (2026-12-24)
  it('waits for the folder to be known', () => expect(newFolder(bar(''))).toContain('disabled=""'))
  it('can be pressed in a folder', () => expect(newFolder(bar('/home/jdoe'))).not.toContain('disabled=""'))
})
