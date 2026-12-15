import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

import { pdfSelectionGuard } from './src/components/pdf/selectionGuard.ts'
import { webDemo } from './src/webDemo.ts'

// Tauri expects a fixed port and doesn't want the screen cleared
export default defineConfig(({ mode }) => {
  // --mode demo: the browser demo for the website, served from /demo/ (src/webDemo.ts); nothing for the app's build
  const { plugins: demo, ...demoBuild } = webDemo(mode)
  return {
    // pdfSelectionGuard: pdf.js's selection listener no longer throws once no PDF text is on screen
    plugins: [react(), tailwindcss(), pdfSelectionGuard(), ...demo],
    // HPC_HUB_PLAIN_ICONS=1: the stock robot for every agent, no brand logos (src/assets/agents/README.md)
    define: { 'import.meta.env.HPC_HUB_PLAIN_ICONS': JSON.stringify(process.env.HPC_HUB_PLAIN_ICONS ?? '') },
    clearScreen: false,
    // fs: the words file is the backend's, hpc_hub/locales/en.json (i18n.tsx)
    server: { port: 5173, strictPort: true, fs: { allow: ['..'] } },
    ...demoBuild,
  }
})
