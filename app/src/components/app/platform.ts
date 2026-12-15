export const inTauri = '__TAURI_INTERNALS__' in window

/** The demo on the website (npm run build:demo, its mode is src/webDemo.ts's DEMO_MODE): no link leaves the page. */
export const inWebDemo = import.meta.env.MODE === 'demo'

/** macOS draws its own window buttons (traffic lights) over our header. */
export const isMac = /Mac/.test(navigator.platform || navigator.userAgent)
