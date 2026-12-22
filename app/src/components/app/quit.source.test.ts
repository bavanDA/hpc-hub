// Settings > Reset HPC Hub: the question shows at once (2026-11-22, "I click on this and still nothing happened":
// it waited for the backend's list of folders first, with no limit, so a slow backend showed nothing).
import { describe, expect, it } from 'vitest'

import { t } from '../../i18n'
import src from './quit.tsx?raw'
import removal from './removal.ts?raw'

const reset = src.slice(src.indexOf('const resetAndQuit'), src.indexOf('}, [close, end, leave])', src.indexOf('const resetAndQuit')))

describe('unsaved text that is not in the storage', () => {
  it('is asked about before the window closes, however it is closed', () => {
    expect(src).toContain('if (await keepNow()) await leave()\n    else askLost()')
    expect(src).toContain('if (!await keepNow()) { e.preventDefault(); askLost() }')
  })
})

describe('Reset and Uninstall never show nothing', () => {
  it('the question shows before anything is asked of the backend', () => {
    expect(reset.indexOf('ask(null)')).toBeGreaterThan(-1)
    expect(reset.indexOf('ask(null)')).toBeLessThan(reset.indexOf("call<ResetInfo>('app.reset_info')"))
    expect(reset).not.toMatch(/^\s*const info = await call<ResetInfo>/m)
  })
  it("what the backend lists fills it in, within a limit, and never reopens a question you closed", () => {
    expect(reset).toContain("within(call<ResetInfo>('app.reset_info'), INFO_MS")
    expect(reset).toContain('if (!open || !info) return')
    expect(reset).toContain('const shut = () => { open = false; close() }')
  })
  it('a permission the reset asks for is said in the question, and gets time to be answered', () => {
    expect(reset).toContain("{kind === 'reset' && info?.note ? <p")
    expect(reset).toContain("kind === 'reset' ? !!note : needsHelper")  // Uninstall asks wherever there is a helper
    // the backend asks only when the question said so: not when its answer came after you chose, or not at all
    expect(reset).toContain("kind === 'reset' ? { asked: !!note } : { erase }")
    expect(reset).toMatch(/if \(!open \|\| !info\) return\s+note = info\.note \?\? ''\s+ask\(info\)/)
  })
  it('Uninstall says first that a permission prompt may come, which program it names, and what a No does', () => {
    expect(reset).toContain("{needsHelper ? <p>{t(isWindows ? 'app.quit.helperWindows' : 'app.quit.helperMac')}</p> : null}")
    expect(reset.indexOf('app.quit.helperWindows')).toBeLessThan(reset.indexOf("t('app.quit.erase')"))
    expect(t('app.quit.helperWindows')).toMatch(/removed first.*“Windows Command Processor”.*Microsoft Windows.*Choose No to stop/)
    expect(t('app.quit.helperMac')).toMatch(/removed first.*“osascript”.*Choose Cancel to stop/)
  })
  it('a backend that never answers the reset itself says so', () => {
    expect(reset).toMatch(/await removeHub\(call, kind === 'reset' \? 'app\.reset' : 'app\.uninstall',/)  // removal.test.ts
    expect(removal).toMatch(/const within = <T,>\(p: Promise<T>, ms: number, what: string\) =>/)
  })
})
