// Where Run on several clusters is wired in, read from the source (these unit tests run without a page).
import { describe, expect, it } from 'vitest'

import running from '../agents/Running.tsx?raw'
import jobs from '../../pages/Jobs.tsx?raw'
import projects from '../../pages/Projects.tsx?raw'
import row from '../projects/ProjectRow.tsx?raw'
import tabs from '../terminals/tabs.ts?raw'
import board from './RunBoard.tsx?raw'
import start from './start.ts?raw'

describe('Run on several clusters', () => {
  it("is in a known project's menu when several clusters exist, and starts a chat there", () => {
    expect(row).toContain("known && canTurbo ? [{ label: t('multirun.start.menu'), icon: Network, onClick: () => act.several(p) }]")
    expect(projects).toContain('several: (p) => void startRun(p, go, toast)')
  })
  it('is on the Agents page when several clusters exist, which asks which project', () => {
    expect(running).toContain("canTurbo && <EButton icon={Network} onClick={() => setSeveral(true)}>{t('multirun.start.menu')}")
    expect(running).toContain('<RunPickDialog onClose={() => setSeveral(false)} />')
  })
  it('puts hpchub there first, then opens the chat tab', () => {
    expect(start).toMatch(/call<Started>\('multirun\.start', \{ cluster: p\.cluster, folder: p\.path \}\)/)
    expect(start).toContain('openTmux(p.cluster, c)')
  })
  it('shows its runs on the Jobs page, read again every 30 s while shown', () => {
    expect(jobs).toContain('<RunsSection />{body}')
    expect(board).toContain('EVERY_MS = 30_000')
    expect(board).toMatch(/setInterval\(\(\) => \{ if \(!document\.hidden\) read\(\) \}, EVERY_MS\)/)
    expect(board).toContain('return () => clearInterval(timer)')
    expect(board).toContain("call<{ stopped: boolean }>('multirun.stop', where)")
  })
  it('tells the backend which clusters have chats open, on every tab change', () => {
    expect(tabs).toContain('subscribe(() => tellChats(getState().tabs))')
    expect(tabs).toContain("call('multirun.chats', { clusters })")
  })
})

describe('One agent for a run', () => {
  it('is picked once, above the clusters, and no cluster has a watcher of its own', async () => {
    const dialog = (await import('./RunClustersDialog.tsx?raw')).default
    expect(dialog.match(/runClusters\.agentLine/g)).toHaveLength(1)
    expect(dialog).not.toContain('runClusters.watcher')
    expect(dialog).toContain("t('terminals.chat.runClusters.queue')")
    expect(dialog).toContain("t('terminals.chat.runClusters.suUsed'")
    expect(dialog).toContain("aria-label={t('app.projects.chooseFolder')}")  // the folder button stays
  })
  it('shows on the board as one line; an older run still lists each watcher', () => {
    expect(board).toContain("t('multirun.board.agentAt'")
    expect(board).toContain('agents.length > 1 &&')
  })
})

describe('Turbo in the chat', () => {
  it("is a button in a Claude or ChatGPT chat's top bar when several clusters exist, beside Limits", async () => {
    const view = (await import('../chat/ChatView.tsx?raw')).default
    expect(view).toContain('hasSeveralClusters(clusters)')
    expect(view).toContain("(agent.id === 'claude' || agent.id === 'codex')")
    expect(view).toContain("{t('terminals.chat.runClusters.button')}")
    expect(view).toContain('{runClusters}\n        {limits}')
  })
  it('sends the picks into the chat the way a typed message goes', async () => {
    const view = (await import('../chat/ChatView.tsx?raw')).default
    const dialog = (await import('./RunClustersDialog.tsx?raw')).default
    expect(view).toContain('onSend={(message) => submit(message)}')
    expect(dialog).toContain("call<{ message: string }>('multirun.save_picks', { cluster, folder, picked: chosen })")
    expect(dialog).toContain('<NotConnected compact cluster={cluster} session={session} what="" />')
  })
})

describe('The SU cap', () => {
  it('is typed on each connected cluster in the Turbo window, and a bad one stops "Use these"', async () => {
    const dialog = (await import('./RunClustersDialog.tsx?raw')).default
    expect(dialog).toContain("placeholder={t('terminals.chat.runClusters.noCap')} title={t('terminals.chat.runClusters.capTip', { cluster: r.name })}")
    expect(dialog).toContain("t('terminals.chat.runClusters.capBad', { cluster: r.name })")
    expect(dialog).toContain('disabled={!chosen.length || saving || badCap || allOff}')
  })
  it('shows on the board above the jobs, and Change cap is for the run the board reads', () => {
    expect(board.indexOf('<SuRow')).toBeLessThan(board.indexOf('<table'))
    expect(board).toContain('const where = { cluster: run.cluster, folder: run.folder, run: run.id }')
    expect(board).toContain("useCall<RunStatus>('multirun.status', where)")
    expect(board).toContain('<CapDialog where={where} cid={capping.id}')
    expect(board).toContain('onSaved={read}')
    expect(board).toMatch(/\{line\.full && <>[\s\S]*multirun\.board\.changeCap/)  // only at the cap
  })
})

describe('Jobs here', () => {
  it('stops "Use these" while every ticked cluster has it off, and says why', async () => {
    const dialog = (await import('./RunClustersDialog.tsx?raw')).default
    expect(dialog).toContain('const allOff = !!rows && noJobsAnywhere(rows)')
    expect(dialog).toContain("{allOff && <p className=\"px-5 pt-3 text-sm text-bad\">{t('terminals.chat.runClusters.allOff')}</p>}")
  })
  it('shows on the board as plain words in each job of that cluster', () => {
    expect(board).toContain("j.cells[c.id] === 'nojobs' ? <span className=\"whitespace-nowrap text-dim\">{cellText('nojobs')}</span>")
  })
})
