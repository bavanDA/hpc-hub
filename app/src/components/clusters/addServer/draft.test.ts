// The Add a server form lives outside the window (draft.ts): Open Terminal goes to the Terminals page, where you type
// the server's password, and back on Clusters the window opens again as it was and asks to Check once more.
import { afterEach, describe, expect, it } from 'vitest'

import page from '../../../pages/Clusters.tsx?raw'
import dialog from './AddServerDialog.tsx?raw'
import put from './PutKey.tsx?raw'
import { clearDraft, getDraft, openDraft, setDraft } from './draft'

afterEach(clearDraft)

describe('the form after a page change', () => {
  it('keeps what was typed and picked while the window is gone', () => {
    openDraft()
    setDraft({ name: 'Lab server', host: 'lab.example.edu', user: 'jdoe', port: '2222', choice: 'new' })
    setDraft({ left: true })  // Open Terminal: the Clusters page and its window go away
    expect(getDraft()).toMatchObject({ open: true, name: 'Lab server', host: 'lab.example.edu', user: 'jdoe',
      port: '2222', choice: 'new', left: true })
  })
  it('opening again keeps a half done form; Cancel or Add server empties it', () => {
    setDraft({ host: 'lab.example.edu' })
    openDraft()
    expect(getDraft().host).toBe('lab.example.edu')
    clearDraft()
    expect(getDraft()).toMatchObject({ open: false, host: '', user: '', port: '22', choice: null, made: null })
  })
  it('the Clusters page opens the window from the draft, not from state of its own', () => {
    expect(page).toContain('const adding = useDraft().open')
    expect(page).toContain('{adding && <AddServerDialog />}')
    expect(page).toContain('onClick={openDraft}')
  })
  it('the window keeps no field of its own: every field is the draft', () => {
    expect(dialog).toContain('const d = useDraft()')
    expect(dialog).not.toMatch(/useState\([^)]*\)[^\n]*(name|host|user|port)/)
    expect(dialog).toContain('onClose={clearDraft}')
  })
  it('Open Terminal marks the draft and goes to Terminals; back on Clusters the window asks to Check again', () => {
    expect(put).toContain("call<{ argv: string[]; title: string }>('servers.copy_key_terminal', target)")
    expect(put).toContain('(await tabs()).openCommand(r.title, r.argv)')
    expect(put).toContain('setDraft({ left: true })')
    expect(put).toContain("go('terminals')")
    expect(dialog).toContain("d.left ? t('clusters.addServer.back')")
    expect(dialog).toContain('setDraft({ left: false })')
  })
})

describe('the Add a server window', () => {
  it('Add server is on only after a good Check', () => {
    expect(dialog).toContain('const ready = addReady(')
    expect(dialog).toMatch(/kind="primary" disabled=\{!ready \|\| !!busy\} onClick=\{add\}/)
    expect(dialog).toContain('if (!ready || !target || !check) return')
  })
  it('a pasted address fills the user name and port', () => {
    expect(dialog).toContain("onPaste={(e) => { if (onAddress(e.clipboardData.getData('text'))) e.preventDefault() }}")
  })
  it('sends what Check read with the server', () => {
    expect(dialog).toContain("call<Cluster>('servers.add', { name, ...target, machine: check.result.machine ?? null")
    expect(dialog).toContain('addCluster(c); clearDraft()')
  })
})
