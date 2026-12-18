import { execFileSync } from 'node:child_process'

import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

import { pdfSelectionGuard } from './src/components/pdf/selectionGuard.ts'
import { webDemo } from './src/webDemo.ts'

const COMMIT = /^[0-9a-f]{7,40}$/

const gitHead = () => execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })

/** The short commit the build is made from, for the About window: CI's GITHUB_SHA, else git's, else '' (a build
 * with no git, or outside a git folder, leaves it out of About). */
export function buildCommit(env = process.env, git = gitHead): string {
  const ci = env.GITHUB_SHA?.trim().toLowerCase() ?? ''
  if (COMMIT.test(ci)) return ci.slice(0, 7)
  try {
    const head = git().trim().toLowerCase()
    return COMMIT.test(head) ? head.slice(0, 7) : ''
  } catch { // quiet: no git or no repository, so the build has no commit to show
    return ''
  }
}

// Tauri expects a fixed port and doesn't want the screen cleared
export default defineConfig(({ mode }) => {
  // --mode demo: the browser demo for the website, served from /demo/ (src/webDemo.ts); nothing for the app's build
  const { plugins: demo, ...demoBuild } = webDemo(mode)
  return {
    // pdfSelectionGuard: pdf.js's selection listener no longer throws once no PDF text is on screen
    plugins: [react(), tailwindcss(), pdfSelectionGuard(), ...demo],
    // HPC_HUB_PLAIN_ICONS=1: the stock robot for every agent, no brand logos (src/assets/agents/README.md)
    // HPC_HUB_COMMIT: the short commit shown in About
    define: {
      'import.meta.env.HPC_HUB_PLAIN_ICONS': JSON.stringify(process.env.HPC_HUB_PLAIN_ICONS ?? ''),
      'import.meta.env.HPC_HUB_COMMIT': JSON.stringify(buildCommit()),
    },
    clearScreen: false,
    // fs: the words file is the backend's, hpc_hub/locales/en.json (i18n.tsx)
    server: { port: 5173, strictPort: true, fs: { allow: ['..'] } },
    ...demoBuild,
  }
})
