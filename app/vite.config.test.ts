// The config as Vite reads it: --mode demo (npm run build:demo) builds the website's demo for /demo/, and the app's own
// build (npm run build, Tauri) keeps its address and folder (src/webDemo.ts).
import { readFileSync } from 'node:fs'

import { resolveConfig } from 'vite'
import { describe, expect, it } from 'vitest'

import { DEMO_BASE, DEMO_MODE, DEMO_OUT, demoFileName } from './src/webDemo.ts'
import { buildCommit } from './vite.config.ts'

const here = (file: string) => new URL(file, import.meta.url).pathname
const resolved = (mode: string) => resolveConfig({ configFile: here('vite.config.ts'), mode, logLevel: 'silent' }, 'build')
const scripts = (JSON.parse(readFileSync(here('package.json'), 'utf8')) as { scripts: Record<string, string> }).scripts

describe('vite.config.ts', () => {
  it('gives --mode demo the /demo/ address, its own folder and its icon', async () => {
    const demo = await resolved(DEMO_MODE)
    expect(demo.base).toBe(DEMO_BASE)
    expect(demo.build.outDir).toBe(DEMO_OUT)
    expect(demo.plugins.map((p) => p.name)).toContain('hpc-hub-demo-icon')
    // Vite loads the config on its own, so the function is a copy: what it names is checked
    const output = demo.build.rolldownOptions.output
    const name = Array.isArray(output) ? null : output?.assetFileNames
    expect(typeof name).toBe('function')
    for (const names of [['pdf.worker.min.mjs'], ['openjpeg.wasm']]) {
      expect((name as typeof demoFileName)({ names })).toBe(demoFileName({ names }))
    }
  })

  it("leaves the app's build as it was", async () => {
    const app = await resolved('production')
    expect(app.base).toBe('/')
    expect(app.build.outDir).toBe('dist')  // Tauri's frontendDist
    expect(app.plugins.map((p) => p.name)).not.toContain('hpc-hub-demo-icon')
    const output = app.build.rolldownOptions.output
    expect(Array.isArray(output) ? null : output?.assetFileNames).toBeUndefined()
  })

  it('the demo has a script of its own; the app build runs without a mode', () => {
    expect(scripts['build:demo']).toBe(`tsc -b && vite build --mode ${DEMO_MODE}`)
    expect(scripts.build).toBe('tsc -b && vite build')
  })

  it("names the build's commit for About: CI's, else git's, else none", async () => {
    const sha = '0123456789abcdef0123456789abcdef01234567'
    const noGit = () => { throw new Error('spawn git ENOENT') }
    expect(buildCommit({ GITHUB_SHA: sha }, noGit)).toBe('0123456')
    expect(buildCommit({}, () => 'ABCDEF0123456789\n')).toBe('abcdef0')
    expect(buildCommit({ GITHUB_SHA: '' }, () => `${sha}\n`)).toBe('0123456')
    expect(buildCommit({}, noGit)).toBe('')  // no git: the build still works, About leaves the commit out
    expect(buildCommit({ GITHUB_SHA: 'not a commit' }, () => 'fatal: not a git repository')).toBe('')
    const app = await resolved('production')
    expect(app.define?.['import.meta.env.HPC_HUB_COMMIT']).toMatch(/^"([0-9a-f]{7})?"$/)
  })
})
