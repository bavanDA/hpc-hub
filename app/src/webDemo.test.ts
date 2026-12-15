// The browser demo for the website (hpchub.staylazy.app/demo/): `npm run build:demo` builds it for /demo/, and the
// app's own build (npm run build, Tauri) stays as it was.
// vite.config.test.ts checks the config itself.
import { describe, expect, it } from 'vitest'

import platform from './components/app/platform.ts?raw'
import { DEMO_MODE, demoFileName, webDemo } from './webDemo'

describe('the demo build', () => {
  it('lives at /demo/ and builds into dist-demo/, with its own icon', () => {
    const demo = webDemo(DEMO_MODE)
    expect(demo.base).toBe('/demo/')
    expect(demo.build).toEqual({ outDir: 'dist-demo', emptyOutDir: true,
      rolldownOptions: { output: { assetFileNames: demoFileName } } })
    expect(demo.plugins.map((p) => p.name)).toEqual(['hpc-hub-demo-icon'])
    // the icon is bundled with the page, so the browser doesn't ask the site for /favicon.ico
    expect(demo.plugins[0].transformIndexHtml.handler()).toEqual([{ tag: 'link',
      attrs: { rel: 'icon', type: 'image/png', href: '/src-tauri/icons/32x32.png' }, injectTo: 'head' }])
  })

  it("names pdf.js's worker .js, which any web server sends as a script; other files keep their ending", () => {
    expect(demoFileName({ names: ['pdf.worker.min.mjs'] })).toBe('assets/[name]-[hash].js')
    expect(demoFileName({ names: ['inter-latin-400-normal.woff2'] })).toBe('assets/[name]-[hash][extname]')
    expect(demoFileName({ names: ['openjpeg.wasm'] })).toBe('assets/[name]-[hash][extname]')
    expect(demoFileName({ names: [] })).toBe('assets/[name]-[hash][extname]')
  })

  it('adds nothing to any other mode', () => {
    for (const mode of ['production', 'development', 'test']) expect(webDemo(mode)).toEqual({ plugins: [] })
  })

  it('the app knows the demo by the same mode', () => {
    expect(platform).toContain(`export const inWebDemo = import.meta.env.MODE === '${DEMO_MODE}'`)
  })
})
