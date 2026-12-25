// Files pasted into the chat's message box: a PDF, a table, a log copied in the file manager (2026-12-11, the owner:
// "I can't copy paste pdf into the chat ... maybe the directory that we are chatting you can add tmp"). Each goes up
// to tmp/pasted in the chat's folder (terminals.paste_file), waits above the box under its name, and its path goes
// with your message, after your words and the pictures (pasteImage.ts).
import { dropEnd } from '../../text'
import { inTauri } from '../app/platform'
import { noted } from '../report/recent'

type Item = { kind: string; getAsFile: () => File | Blob | null }
type Pasted = { items: ArrayLike<Item>; types?: ArrayLike<string>; getData: (kind: string) => string }

/** The files a paste carries itself (Windows and browsers give their bytes). */
export const filesIn = (data: Pasted): File[] => Array.from(data.items).filter((i) => i.kind === 'file')
  .map((i) => i.getAsFile()).filter((f): f is File => !!f)

const LOCAL = /^(?:file:\/\/|\/[^/\s][^/]*\/|[A-Za-z]:\\|\\\\)/

/** A paste that brings only where the files are (Linux gives a copied file as text): worth asking the system whether
 *  files are copied. A path you copied as text looks the same, and then pastes as text. */
export function maybeCopied(data: Pasted): boolean {
  const uris = data.getData('text/uri-list')
  if (/^file:\/\//m.test(uris)) return true
  // Linux's web view names the kind and hides the rest; left alone, it typed the file's path into the message
  // (2026-12-11 owner: "remove the link that you are sending when I paste the pdf")
  if (!uris && !data.getData('text/plain') && Array.from(data.types ?? []).includes('text/uri-list')) return true
  const lines = data.getData('text/plain').split(/\r?\n/).filter((l) => l.trim())
  return lines.length > 0 && lines.every((l) => LOCAL.test(l))
}

/** The files copied on this computer, by their paths; none outside the app, or when it can't be asked. */
export async function copiedFiles(): Promise<string[]> {
  if (!inTauri) return []
  try {
    const { invoke } = await import('@tauri-apps/api/core')
    return await invoke<string[]>('clipboard_files')
  } catch (e) {
    return noted('Could not read the copied files', [] as string[])(e)
  }
}

/** Text put where the cursor is, as a paste does (Ctrl+Z takes it back). */
export function typeInto(el: HTMLTextAreaElement, text: string, set: (value: string) => void) {
  const { selectionStart: from, selectionEnd: to, value } = el
  el.focus()
  if (!document.execCommand?.('insertText', false, text)) set(value.slice(0, from) + text + value.slice(to))
}

/** What a path is called: its last part, on any system. */
export const nameOf = (path: string) => dropEnd(path, /[\\/]/).split(/[\\/]/).pop() || path

const PLACE = /\/(?:tmp|\.hpc-hub)\/pasted\/$/

/** Is path a file in a folder of pasted files? With quotes around it, that folder is in another one, and the name may
 *  have spaces. */
function isPasted(path: string, quoted: boolean): boolean {
  const name = path.lastIndexOf('/') + 1, folder = PLACE.exec(path.slice(Math.max(0, name - 20), name))
  if (!folder || path[0] !== '/' || name === path.length) return false
  return quoted ? !path.includes('\n') && name > folder[0].length : !path.includes('"', name)
}

/** Your message as it is shown: the rest, and the files you pasted (their paths taken off its end). Only at the end of
 *  a message, where withFiles puts them: a path you wrote among your words stays there. */
export function splitFiles(text: string): { rest: string; files: string[] } {
  const files: string[] = []
  let left = text.length  // the message goes up to here
  for (;;) {
    let end = left
    while (end > 0 && /\s/.test(text[end - 1])) end--
    const quoted = text[end - 1] === '"'
    if (quoted) end--
    let from = end
    while (from > 0 && (quoted ? text[from - 1] !== '"' : !/\s/.test(text[from - 1]))) from--
    const start = quoted ? from - 1 : from  // with its quote
    if (start < 0 || (start > 0 && !/\s/.test(text[start - 1])) || !isPasted(text.slice(from, end), quoted)) break
    files.push(text.slice(from, end))
    left = Math.max(0, start - 1)
  }
  return { rest: text.slice(0, left), files: files.reverse() }
}

/** What goes to the agent: your message, then each file's path (in quotes when a folder's name has a space). */
export const withFiles = (message: string, paths: string[]) =>
  [message.trim(), ...paths.map((p) => (/\s/.test(p) ? `"${p}"` : p))].filter(Boolean).join(' ')
