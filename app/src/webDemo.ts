// The browser demo for the website, hpchub.staylazy.app/demo/: `npm run build:demo` (vite build --mode demo) builds
// the same app into dist-demo/, to be served from /demo/. Outside Tauri the app answers every call from src/demo
// (rpc.ts), so the build needs no switch of its own: only the address it lives at. The desktop build (any other
// mode) gets nothing from here.

export const DEMO_MODE = 'demo'
export const DEMO_BASE = '/demo/'
export const DEMO_OUT = 'dist-demo'

// Vite's own Plugin type is not imported: it brings Node's types into the app's (selectionGuard.ts)
type Tag = { tag: string; attrs: Record<string, string>; injectTo: 'head' }
type Step = { name: string; transformIndexHtml: { order: 'pre'; handler: () => Tag[] } }

/** The page's icon: without one the browser asks the site's root for /favicon.ico, outside /demo/. */
export function demoIcon(): Step {
  return {
    name: 'hpc-hub-demo-icon',
    // 'pre': before Vite reads the page, so the icon is bundled under /demo/assets/ like any other file
    transformIndexHtml: { order: 'pre', handler: () => [
      { tag: 'link', attrs: { rel: 'icon', type: 'image/png', href: '/src-tauri/icons/32x32.png' }, injectTo: 'head' }] },
  }
}

/** A file's name in the demo: pdf.js's worker (pdf.worker.min.mjs) ends in .js, since a web server that doesn't know .mjs
 *  (the site's nginx) sends it as a download, and the browser then refuses to run it. */
export function demoFileName({ names }: { names: string[] }): string {
  return names[0]?.endsWith('.mjs') ? 'assets/[name]-[hash].js' : 'assets/[name]-[hash][extname]'
}

type Build = { outDir: string; emptyOutDir: boolean
  rolldownOptions: { output: { assetFileNames: typeof demoFileName } } }

/** What the demo build adds to vite.config.ts; empty for every other mode. */
export function webDemo(mode: string): { base?: string; build?: Build; plugins: Step[] } {
  if (mode !== DEMO_MODE) return { plugins: [] }
  return { base: DEMO_BASE, plugins: [demoIcon()],
    build: { outDir: DEMO_OUT, emptyOutDir: true, rolldownOptions: { output: { assetFileNames: demoFileName } } } }
}
