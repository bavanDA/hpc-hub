import { describe, expect, it } from 'vitest'

import askAll from './AskAllDialog.tsx?raw'
import open from './OpenDialog.tsx?raw'
import files from '../../pages/Files.tsx?raw'
import addServer from '../clusters/addServer/AddServerDialog.tsx?raw'

// a server of your own without Slurm: VS Code runs as a Slurm job and a node size means nothing there
describe('a server without Slurm in the Open, Ask all and Files windows', () => {
  it('Open lists no VS Code there', () => {
    expect(open).toMatch(/places\(\)\.filter\(\(\[key\]\) => key !== 'vscode' \|\| !bare\)/)
    expect(open).toMatch(/const bare = noSlurm\(/)
  })

  it('Files offers no VS Code in its menu there', () => {
    expect(files).toMatch(/vscode: noSlurm\(active, sessions\[cluster\]\) \? undefined :/)
  })

  it('Ask all asks for no node size there, and sends none', () => {
    expect(askAll).toMatch(/\{bare \? null : setup\.node/)
    expect(askAll).toMatch(/profile: setup\.node \|\| bare \? null : sendable\(profile\)/)
    expect(askAll).toMatch(/disabled=\{!setup\.node && !bare && !fits\}/)
  })

  it('a long address as the name is cut to what a name may be', () => {
    expect(addServer).toMatch(/target\.host\.slice\(0, 60\)/)
  })
})
