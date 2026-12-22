// The app's own Vite config, for Stryker's run only (stryker.config.json). Stryker writes its mutants into the files
// it tests (--inPlace), and many tests read a file's text (import view from './ChatView.tsx?raw'): they found the
// rewritten text, failed before any mutant was tried, and ended the run. Here such an import gives the text as it was
// checked out: the workflow copies app/src to MUTATION_SOURCES first. The code that runs is still the mutated one.
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { defineConfig, mergeConfig } from 'vite'

import app from '../vite.config.ts'
import { asCheckedOut } from './as-checked-out.mts'

const SRC = resolve('src')

const sourcesAsCheckedOut = (copy) => ({
  name: 'sources-as-checked-out',
  enforce: 'pre',
  load(id) {
    const file = asCheckedOut(id, copy, SRC)
    return file ? `export default ${JSON.stringify(readFileSync(file, 'utf8'))}` : null
  },
})

export default defineConfig((env) => {
  const copy = process.env.MUTATION_SOURCES
  if (!copy || !existsSync(copy)) throw new Error('MUTATION_SOURCES must name a copy of app/src made before the run')
  return mergeConfig(app(env), { plugins: [sourcesAsCheckedOut(copy)] })
})
