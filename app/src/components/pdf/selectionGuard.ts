// pdf.js's text layer keeps one selectionchange listener on the whole document. With no PDF text on screen left in
// its list, that listener asks getComputedStyle about undefined, and on Linux (WebKit) every text selection anywhere
// in the app, a terminal's included, then threw "Argument 1 ('element') to Window.getComputedStyle must be an
// instance of Element" (owner's report, 0.2.11-beta.109, Terminals page). With no PDF text there is nothing for it to
// do, so the build adds that check at the top of the listener.

const AT = `document.addEventListener("selectionchange", () => {`
const GUARD = `\n      if (this.#textLayers.size === 0) return; // HPC Hub: no PDF text on screen (selectionGuard.ts)`

/** pdf_viewer.mjs with the check added; throws when pdf.js changed and the place is gone, so an update notices. */
export function guardSelection(code: string): string {
  const at = code.indexOf(AT)
  if (at < 0 || code.indexOf(AT, at + 1) >= 0) throw new Error('selectionGuard: pdf.js changed, check its selectionchange listener')
  return code.slice(0, at + AT.length) + GUARD + code.slice(at + AT.length)
}

// Vite's own Plugin type is not imported: it brings Node's types into the app's (setTimeout's return type changes)
type Step = { name: string; enforce: 'pre'; transform: (code: string, id: string) => { code: string; map: null } | null }

/** The Vite step that applies it to pdf.js's viewer. */
export function pdfSelectionGuard(): Step {
  return {
    name: 'hpc-hub-pdf-selection-guard',
    enforce: 'pre',
    transform(code, id) {
      const [file, query = ''] = id.split('?')
      // ?raw is the file as a string (a test reads it so), not the code that runs
      if (!/pdfjs-dist[\\/]web[\\/]pdf_viewer\.mjs$/.test(file) || /(^|&)raw(&|=|$)/.test(query)) return null
      return { code: guardSelection(code), map: null }
    },
  }
}
