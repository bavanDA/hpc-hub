// The minimized report's bar, and the report's window, are over every other window: 2026-12-08 report, "sometimes the
// bug happens in a pop up window, for example in getting nodes. In that case, we cannot screenshot the window".
import { describe, expect, it } from 'vitest'

import eDialog from '../e/EDialog.tsx?raw'
import report from './ReportDialog.tsx?raw'

const files = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
const layer = (classes: string) => Number(/(?:^|\s)z-\[?(\d+)\]?/.exec(classes)?.[1] ?? 0)

/** Every window over the page: what is fixed over all of it. */
const windows = Object.entries(files).flatMap(([file, text]) =>
  [...text.matchAll(/(?:className=")([^"]*\bdialog-scrim\b[^"]*)"/g)].map((m) => ({ file, z: layer(m[1]) })))
const bar = layer(/className="([^"]*fixed bottom-4 left-1\/2[^"]*)"/.exec(report)?.[1] ?? '')
const above = Number(/above \? 'z-\[(\d+)\]'/.exec(eDialog)?.[1] ?? 0)

describe('a report about a pop-up window', () => {
  it('finds the windows it is compared with', () => {
    expect(windows.map((w) => w.file)).toEqual(expect.arrayContaining(['../e/Confirm.tsx', '../ui/Dialog.tsx',
      '../clusters/DuoDialog.tsx']))
  })
  it('has its bar over each of them, so it can be clicked with one open', () => {
    expect(windows.filter((w) => w.z >= bar)).toEqual([])
  })
  it('comes back over them once the picture is taken', () => {
    expect(windows.filter((w) => w.z >= above)).toEqual([])
    expect(report).toMatch(/<EDialog title=\{user[^>]*\n\s*above /)
  })
  it('leaves only itself out of the picture', () => {
    expect(report).toContain('captureWindow((el) => el === bar.current?.parentElement)')
  })
})
