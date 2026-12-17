import type { ITheme } from '@xterm/xterm'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { copyText as appCopy, readClipboard, readImage } from '../app/clipboard'
import { isDark } from '../../theme'
import { noted } from '../report/recent'
import { imageIn } from './imageData'
import { pasteImage } from './pasteImage'
import type { Tab } from './tabs'

export function theme(): ITheme {
  return isDark()
    ? { background: '#1d1d20', foreground: '#ffffff', cursor: '#ffffff', selectionBackground: 'rgba(120,174,237,0.35)' }
    : { background: '#ffffff', foreground: '#2e2e33', cursor: '#2e2e33', selectionBackground: 'rgba(53,132,228,0.25)',
      yellow: '#9c6e03', brightYellow: '#b58300', white: '#77767b', brightWhite: '#5e5c64' }
}

// Settings: Select to copy and Right-click to paste. Read once, then kept up to date by the Settings dialog.
let selectToCopy = true
let rightClickPaste = false
call<{ select_to_copy: boolean; right_click_paste: boolean }>('preferences.get')
  .then((p) => { selectToCopy = p.select_to_copy; rightClickPaste = !!p.right_click_paste })
    .catch(noted('Could not read the terminal settings'))
export const setSelectToCopy = (on: boolean) => { selectToCopy = on }
export const setRightClickPaste = (on: boolean) => { rightClickPaste = on }
/** A right-click pastes rather than opening the menu: Right-click to paste is on and Ctrl isn't held. */
export const rightClickPastes = (e: { ctrlKey: boolean }) => rightClickPaste && !e.ctrlKey

export async function copyText(text: string): Promise<boolean> {
  try {
    // WebKit drops a web copy that isn't right after a click (select to copy waits 300 ms), so try Tauri's first
    await appCopy(text).catch(() => navigator.clipboard.writeText(text))
    return true
  } catch {  // quiet: the old way below
    // Some webviews only allow the old way
    const area = Object.assign(document.createElement('textarea'), { value: text })
    document.body.append(area)
    area.select()
    const ok = document.execCommand('copy')
    area.remove()
    return ok
  }
}

export function copy(tab: Tab, notify: (text: string) => void) {
  if (tab.term.hasSelection()) {
    copyText(tab.term.getSelection()).then((ok) => notify(ok ? t('common.copied') : t('common.couldNotCopy')))
  } else if (tab.session && tab.kind === 'tmux') {
    copyTmux(tab, notify)
  }
}

export async function paste(tab: Tab, notify: (text: string) => void) {
  const image = await readImage()
  if (image && tab.session) return pasteImage(tab, image, notify)
  const text = await readClipboard()
  if (text === null) notify(t('terminals.view.cantReadClipboard'))
  else if (text) tab.term.paste(text)
}

/** A drag inside tmux (mouse on) selects in tmux, not here: its copy buffer has the text. */
function copyTmux(tab: Tab, notify: (text: string) => void) {
  call<string>('terminals.buffer', { cluster: tab.cluster, node: tab.node })
    .then(async (text) => { if (text && await copyText(text)) notify(t('common.copied')) })
    .catch(noted('Could not copy the tmux buffer'))
}

/** Ctrl+Shift+C and Ctrl+Shift+V; Ctrl+C copies when text is selected (else it interrupts). Selecting copies
 * too when Select to copy is on. */
export function clipboardKeys(tab: Tab, notify: (text: string) => void) {
  const { term } = tab
  term.attachCustomKeyEventHandler((e) => {
    if (e.type !== 'keydown' || !e.ctrlKey || e.altKey || e.metaKey) return true
    const key = e.key.toLowerCase()
    if (key === 'c' && (e.shiftKey || term.hasSelection())) {
      e.preventDefault()
      copy(tab, notify)
      return false
    }
    if (key === 'v') {
      // Ctrl+V and Ctrl+Shift+V both paste (an image goes up as a file; text pastes into xterm). Sending raw Ctrl+V
      // (\x16) to agents over SSH makes them try to read the cluster's X11 clipboard (xclip) and fails.
      e.preventDefault()
      void paste(tab, notify)
      return false
    }
    return true
  })
  // Ctrl+V or the system's paste with an image on the clipboard: before xterm, which only takes text
  tab.el.addEventListener('paste', (e) => {
    const items = [...(e.clipboardData?.items ?? [])].filter((i) => i.kind === 'file')
    const at = imageIn(items)
    const blob = at >= 0 ? items[at].getAsFile() : null
    if (!blob) return
    e.preventDefault()
    e.stopPropagation()
    void pasteImage(tab, blob, notify)
  }, true)
  let pending: number | undefined
  term.onSelectionChange(() => {
    clearTimeout(pending)
    pending = setTimeout(() => selectToCopy && term.hasSelection() && copyText(term.getSelection()), 300)
  })
  dragSelects(tab)
  let down: { x: number; y: number; shift: boolean } | null = null
  tab.el.addEventListener('mousedown', (e) => { down = e.button === 0 ? { x: e.x, y: e.y, shift: e.shiftKey } : null })
  tab.el.addEventListener('mouseup', (e) => {
    const moved = down && !down.shift && Math.abs(e.x - down.x) + Math.abs(e.y - down.y) > 6
    down = null
    if (moved && tab.session && tab.kind === 'tmux') {
      setTimeout(() => !term.hasSelection() && copyTmux(tab, notify), 250)
    }
  })
}

const MAC = navigator.userAgent.includes('Mac')

/** A program that takes the mouse (tmux, an agent) gets clicks, but a drag selects here, as Shift+drag does, so it
 *  copies like any other text. The press is held back until the mouse moves or comes up: moved, it goes to xterm
 *  as a forced selection (Shift, or Option on a Mac); not moved, the program gets the click after all. */
export function dragSelects(tab: Pick<Tab, 'term' | 'el'>) {
  const { term, el } = tab
  if (MAC) term.options.macOptionClickForcesSelection = true
  let held: MouseEvent | null = null
  const replay = (e: MouseEvent, force: boolean) => {
    const again = new MouseEvent('mousedown', { bubbles: true, cancelable: true, composed: true, view: window,
      clientX: e.clientX, clientY: e.clientY, screenX: e.screenX, screenY: e.screenY, button: e.button,
      buttons: e.buttons || 1, detail: e.detail, ctrlKey: e.ctrlKey, metaKey: e.metaKey,
      shiftKey: force ? !MAC || e.shiftKey : e.shiftKey, altKey: force ? MAC || e.altKey : e.altKey })
    passing = true
    e.target?.dispatchEvent(again)
    passing = false
  }
  let passing = false
  el.addEventListener('mousedown', (e) => {
    if (passing || e.button !== 0 || e.shiftKey || e.altKey || term.modes.mouseTrackingMode === 'none') return
    e.stopImmediatePropagation()
    e.preventDefault()
    held = e
    term.focus()
  }, true)
  window.addEventListener('mousemove', (e) => {
    if (!held || Math.abs(e.clientX - held.clientX) + Math.abs(e.clientY - held.clientY) < 5) return
    const start = held
    held = null
    replay(start, true)
  }, true)
  window.addEventListener('mouseup', () => {
    if (!held) return
    const start = held
    held = null
    replay(start, false)  // a click: the program has it, and the mouseup follows as usual
  }, true)
}
