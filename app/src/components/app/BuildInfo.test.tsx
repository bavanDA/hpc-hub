// About: the version, the commit the build came from, and a link to the release files' build records on GitHub
// (.github/workflows/build.yml attests every file it publishes).
import { isValidElement, type ReactElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { en } from '../../i18n'
import about from './About.tsx?raw'
import buildInfo from './BuildInfo.tsx?raw'

const opened = vi.hoisted(() => [] as string[])
vi.mock('./openLink', () => ({ openLink: async (url: string) => { opened.push(url) } }))

const { BUILD_RECORD, BuildInfo } = await import('./BuildInfo')

type El = ReactElement<{ children?: unknown; onClick?: () => void }>

function clickable(node: unknown): El[] {
  if (Array.isArray(node)) return node.flatMap(clickable)
  if (!isValidElement(node)) return []
  const el = node as El
  if (typeof el.type === 'function') return clickable((el.type as (p: unknown) => unknown)(el.props))
  return [...(el.props.onClick ? [el] : []), ...clickable(el.props.children)]
}

describe('About: build info', () => {
  it('shows the commit the build came from, and Build record', () => {
    const html = renderToStaticMarkup(<BuildInfo commit="abc1234" />)
    expect(html).toContain('Commit abc1234')
    expect(html).toMatch(/<button[^>]*>.*Build record<\/button>/)
    expect([en.app.about.commit, en.app.about.buildRecord]).toEqual(['Commit {commit}', 'Build record'])
  })

  it('a build with no git leaves the commit out', () => {
    const html = renderToStaticMarkup(<BuildInfo commit="" />)
    expect(html).not.toContain('Commit')
    expect(html).toContain('Build record')
  })

  it("Build record opens GitHub's list of HPC Hub's build records", () => {
    const [button] = clickable(<BuildInfo commit="abc1234" />)
    button.props.onClick?.()
    expect(opened).toEqual(['https://github.com/bavanDA/hpc-hub/attestations'])
    expect(BUILD_RECORD).toBe('https://github.com/bavanDA/hpc-hub/attestations')
  })

  it('the About window shows it under the version, with the commit vite.config.ts gives the build', () => {
    expect(buildInfo).toContain("import.meta.env.HPC_HUB_COMMIT ?? ''")
    expect(about.indexOf('<BuildInfo commit={BUILD_COMMIT} />')).toBeGreaterThan(about.indexOf("t('app.about.version'"))
  })
})
