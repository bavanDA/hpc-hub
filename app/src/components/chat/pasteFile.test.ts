import { describe, expect, it, vi } from 'vitest'

import { copiedFiles, filesIn, maybeCopied, nameOf, splitFiles, typeInto, withFiles } from './pasteFile'
import { splitPictures, withPictures } from './pasteImage'
import view from './ChatView.tsx?raw'

vi.mock('../app/platform', () => ({ inTauri: false }))

const pdf = new File(['%PDF'], 'paper.pdf', { type: 'application/pdf' })
const file = (f: File | null = pdf) => ({ kind: 'file', type: f?.type ?? '', getAsFile: () => f })
const words = { kind: 'string', type: 'text/plain', getAsFile: () => null }
const paste = (text = '', uris = '', items: { kind: string; getAsFile: () => File | null }[] = [], types: string[] = []) =>
  ({ items, types, getData: (kind: string) => (kind === 'text/plain' ? text : kind === 'text/uri-list' ? uris : '') })

// 2026-12-11 owner: "I can't copy paste pdf into the chat"
describe('files a paste brings', () => {
  it('are taken with their names, the text beside them left alone', () => {
    expect(filesIn(paste('paper.pdf', '', [words, file()]))).toEqual([pdf])
    expect(filesIn(paste('', '', [file(), file(null)]))).toEqual([pdf])
    expect(filesIn(paste('hello', '', [words]))).toEqual([])
  })
  it('come as their paths on Linux: the system is asked whether files are copied', () => {
    expect(maybeCopied(paste('/home/jdoe/Downloads/my paper.pdf'))).toBe(true)
    expect(maybeCopied(paste('file:///home/jdoe/a.pdf\nfile:///home/jdoe/b.pdf\n'))).toBe(true)
    expect(maybeCopied(paste('', 'file:///home/jdoe/a.pdf\r\n'))).toBe(true)
    expect(maybeCopied(paste('C:\\Users\\jdoe\\a.pdf'))).toBe(true)
  })
  // 2026-12-11 owner: "remove the link that you are sending when I paste the pdf". Measured in WebKitGTK 2.54: the
  // paste of a copied file says text/uri-list and gives "" for it, then types the file's path into the box
  it("are asked for when Linux's web view hides them, so it never types their path", () => {
    const hidden = { kind: 'string', type: 'text/uri-list', getAsFile: () => null }
    expect(maybeCopied(paste('', '', [hidden], ['text/uri-list']))).toBe(true)
    expect(maybeCopied(paste('hello', '', [words], ['text/plain']))).toBe(false)
    expect(maybeCopied(paste('', 'https://example.edu/', [hidden], ['text/uri-list']))).toBe(false)
    expect(maybeCopied(paste('', '', [], []))).toBe(false)  // maybe a picture: asked for apart
    expect(view.indexOf('maybeCopied(e.clipboardData)')).toBeLessThan(view.indexOf('mayHoldPicture(e.clipboardData)'))
    expect(view).toContain('(text ? Promise.resolve(text) : readClipboard()).then(')  // no file after all: its text
  })
  it('words, links, commands and code paste as they always did', () => {
    for (const text of ['', 'hello', '/compact', '/model opus', 'https://example.edu/a.pdf', 'see /home/jdoe/a.pdf',
      '/home/jdoe/a.pdf\nand more words', '// a comment', 'a/b/c']) expect(maybeCopied(paste(text)), text).toBe(false)
    expect(maybeCopied(paste('', 'https://example.edu/a.pdf'))).toBe(false)
  })
  it('outside the app nothing is asked', async () => { expect(await copiedFiles()).toEqual([]) })
  it('a path copied as text still lands at the cursor', () => {
    const box = { selectionStart: 5, selectionEnd: 8, value: 'open ??? now', focus: vi.fn() } as unknown as HTMLTextAreaElement
    const set = vi.fn()
    vi.stubGlobal('document', {})
    typeInto(box, '/home/jdoe/a.txt', set)
    expect(set).toHaveBeenCalledWith('open /home/jdoe/a.txt now')
    vi.stubGlobal('document', { execCommand: () => true })  // the browser typed it itself: undo works
    set.mockClear()
    typeInto(box, 'x', set)
    expect(set).not.toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
  it('are called by their last part on every system', () => {
    expect([nameOf('/home/jdoe/a b.pdf'), nameOf('C:\\Users\\jdoe\\x.csv'), nameOf('/data/dir/')]).toEqual(['a b.pdf', 'x.csv', 'dir'])
  })
})

describe('a message with files', () => {
  const a = '/home/jdoe/graphs/tmp/pasted/paper.pdf', b = '/home/jdoe/.hpc-hub/pasted/table-2.csv'
  const spaced = '/home/jdoe/my work/tmp/pasted/paper.pdf'
  it('goes as your words, then each path', () => {
    expect(withFiles('sum this up ', [a, b])).toBe(`sum this up ${a} ${b}`)
    expect(withFiles('x', [spaced])).toBe(`x "${spaced}"`)
    expect(withFiles('plain', [])).toBe('plain')
  })
  it('shows as your words and the files', () => {
    for (const files of [[a], [a, b], [spaced, a], [b, spaced]]) {
      expect(splitFiles(withFiles('sum this up', files))).toEqual({ rest: 'sum this up', files })
    }
  })
  it('keeps pictures apart', () => {
    const pic = '/home/jdoe/.hpc-hub/pastes/paste-20260101-090000-a1b2c3.png'
    const { rest, files } = splitFiles(withFiles(withPictures('compare', [pic]), [a]))
    expect(files).toEqual([a])
    expect(splitPictures(rest)).toEqual({ words: 'compare', paths: [pic] })
  })
  it('leaves every other path in your words', () => {
    for (const text of [`read ${a} and fix it`, 'open /home/jdoe/tmp/paper.pdf', 'see tmp/pasted/paper.pdf', `"${a} is missing`, '']) {
      expect(splitFiles(text), text).toEqual({ rest: text, files: [] })
    }
  })
})

describe('the message box', () => {
  it("sends them to the chat's own folder, and says when one fails", () => {
    expect(view).toContain("call<string>('terminals.paste_file', { cluster: tab.cluster, folder: state.cwd, id: pasteId(id), ...w })")
    expect(view).toContain("toast(t('terminals.chat.file.couldNotPaste', { error: e.message }), { kind: 'error' })")
  })
  it('waits for the upload, wants a few words, and gives them back when the message is not sent', () => {
    expect(view).toContain("if (going) { toast(t('terminals.chat.file.uploading', { name: going.name })); return }")
    expect(view).toContain("if (withOther && !text.trim()) { toast(t('terminals.chat.file.addWords')); return }")
    expect(view).toContain('if (withOther) setFiles((fs) => [...keptFiles, ...fs])')
  })
  it('a picture is still a picture', () => {
    expect(view).toContain('void pastePictures(pictures)')
    expect(view).toContain("inside.filter((f) => !f.type.startsWith('image/')).forEach(pasteFile)")
  })
})
