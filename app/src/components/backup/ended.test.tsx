// People empty scratch on the sentence that a backup is done, so it is said only when every file is in project.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { summary } from '../../demo/backup_data'
import type { CopyResult, Progress, Summary } from '../../types/backup'
import type { Job } from '../../types/jobs'
import { COLUMNS } from '../jobs/columns'
import { JobRow } from '../jobs/JobRow'
import phoneRow from '../../../../mobile/src/parts/jobs/JobList.tsx?raw'
import watch from '../app/watch.ts?raw'
import { DoneView } from './DoneView'
import { ended } from './ended'
import { RiskView } from './Risk'
import desktop from './BackupFlow.tsx?raw'
import phone from '../../../../mobile/src/parts/backup/Backup.tsx?raw'
import flow from './useBackup.ts?raw'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../clusters/store', () => ({ useClusters: () => ({ clusters: [], sessions: {} }) }))

const FIRST = /[Bb]efore you delete anything in scratch/
const progress = (state: 'done' | 'failed', detail = '') => ({ state, detail }) as Progress
const result = (over: Partial<CopyResult> = {}): CopyResult => ({ copied_files: 8, bytes: 80, verified: 'checksum',
  mismatches: 0, busy: [], failed: [], differ: [], gone: [], notes_path: '/p/from-scratch/BACKUP-NOTES.md',
  unseen: '', ...over })
const noop = () => {}
const page = (r: CopyResult | null, p = progress('done')) => renderToStaticMarkup(<DoneView cluster="c"
  end={{ progress: p, result: r }} onOpen={noop} onWeekly={noop} onAgain={noop} onCheck={noop} />)

describe('a copy that brought every file', () => {
  it('is done, in the notification and on the page', () => {
    expect(ended(progress('done'), result())).toEqual({ title: 'Your backup is done', text: '8 files are safe in project.' })
    expect(page(result())).toContain('Done. 8 files are safe in project.')
    expect(page(result())).not.toMatch(FIRST)
  })
})

describe('a copy with files missing', () => {
  const cases: [string, Partial<CopyResult>, number][] = [
    ['waiting', { busy: ['a', 'b'], busy_count: 700 }, 700],
    ['not copied', { failed: [{ path: 'a', why: 'Permission denied' }], failed_count: 1, mismatches: 1 }, 1],
    ['different', { differ: ['a'], differ_count: 1, mismatches: 1 }, 1],
    ['of an older job, without counts', { busy: ['a'], mismatches: 2 }, 3],
    ['of every kind', { busy: ['a'], gone: ['b'], failed: [{ path: 'c', why: '' }], differ: ['d'], mismatches: 2 }, 4]]
  it.each(cases)('%s: says how many came, and to copy again first', (_, over, n) => {
    const said = ended(progress('done'), result(over))
    expect(said.title).toBe('Your backup is not complete')
    expect(said.text).toBe(`Copied 8 of ${8 + n} files. Before you delete anything in scratch, open Backup and copy again.`)
    const html = page(result(over))
    expect(html).toMatch(FIRST)
    expect(html).toContain('Copy again</')
    expect(html).not.toMatch(/Done\.|safe in project/)
  })
  it('has its buttons above a list of the first names, and says that Copy again is not yet the copy', () => {
    const html = page(result({ busy: Array.from({ length: 500 }, (_, i) => `d/${i}.csv`), busy_count: 700 }))
    expect(html.indexOf('Copy again</')).toBeLessThan(html.indexOf('d/0.csv'))
    expect(html).toContain('d/19.csv')
    expect(html).not.toContain('d/20.csv')
    expect(html).toContain('and 680 more files')
    expect(html).toContain('The copy starts when you select Copy there.')
  })
  it('does not say that every file was checked, and tells each kind apart', () => {
    const html = page(result({ copied_files: 0, busy: ['a'], busy_count: 700, failed: [{ path: 'b', why: 'Permission denied' }],
      failed_count: 1, differ: ['c'], differ_count: 1, mismatches: 2 }))
    expect(html).not.toMatch(/Every (copied )?file was checked/)
    expect(html).toContain('Copied 0 of 702 files.')
    expect(html).toContain('1 file could not be copied.')
    expect(html).toContain('1 file does not match the one in scratch.')
  })
  it('has no empty list for an older result without names', () => {
    const html = page(result({ mismatches: 2, differ: undefined }))
    expect(html).toContain('2 files do not match the ones in scratch.')
    expect(html).not.toContain('Not copied')
  })
  it('says to look when the missing ones went, as another copy brings none', () => {
    const r = result({ gone: ['d/b.csv'], gone_count: 1 })
    expect(ended(progress('done'), r)).toEqual({ title: 'Your backup is not complete',
      text: 'Copied 8 of 9 files. The others were no longer in scratch. Look in Backup before you delete anything in scratch.' })
    expect(page(r)).toContain('Copied 8 of 9 files.')
    expect(page(r)).toContain('d/b.csv')
    expect(page(r)).toMatch(FIRST)
  })
  it('counts when none came', () => {
    const r = result({ copied_files: 0, busy: ['a'] })
    expect(ended(progress('done'), r).text).toMatch(/^Copied 0 of 1 file\. Before/)
    expect(page(r)).toContain('Copied 0 of 1 files.')
  })
})

describe('a copy after a check that did not see all of scratch', () => {
  it.each([['out of time', 'time', 'Your backup is not complete'], ['stopped', 'stopped', 'Your backup is not complete'],
    ['only what goes soon', 'old', 'Your backup is not complete'], ['not noted by an earlier version', null, 'Your copy has ended'],
    ['of an older HPC Hub', undefined, 'Your copy has ended']] as const)('%s: is not done, and says what to do first', (_, unseen, title) => {
    const r = result({ unseen })
    const said = ended(progress('done'), r)
    expect(said.title).toBe(title)
    expect(said.text).toMatch(/^Copied 8 files\. /)
    expect(said.text).toMatch(FIRST)
    expect(page(r)).toContain('Copied 8 files.')
    expect(page(r)).toMatch(FIRST)
    expect(page(r)).not.toMatch(/Done\.|safe in project/)
    expect(page(r).includes('Check scratch again</')).toBe(unseen !== 'old')
  })
  it('names how many folders it could not read', () => {
    const r = result({ unread_count: 2 })
    expect(ended(progress('done'), r)).toEqual({ title: 'Your copy has ended', text: 'Copied 8 files. The check did not read '
      + '2 folders or files in scratch, so they were not copied. Look at them before you delete anything in scratch.' })
    expect(page(r)).toContain('The check did not read 2 folders or files in scratch')
    expect(page(r)).not.toMatch(/Done\.|safe in project/)
  })
  it('counts one file as one', () => {
    expect(page(result({ copied_files: 1 }))).toContain('Done. 1 file is safe in project.')
    expect(ended(progress('done'), result({ copied_files: 1 })).text).toBe('1 file is safe in project.')
    expect(page(result({ copied_files: 1, unseen: 'stopped' }))).toMatch(/Copied 1 file\.[\s\S]*Every copied file was checked/)
  })
  it('does not call a copy of nothing done', () => {
    const r = result({ copied_files: 0, bytes: 0 })
    expect(ended(progress('done'), r).text).toBe('There were no files to copy.')
    expect(page(r)).toContain('There were no files to copy.')
    expect(page(r)).not.toMatch(/Done\.|safe in project|Every file/)
  })
  it('still says to copy again first when listed files are missing', () => {
    const html = page(result({ busy: ['a'], unseen: 'stopped' }))
    expect(html).toContain('Copied 8 of 9 files.')
    expect(html).toContain('Copy again before you delete anything in scratch.')
    expect(html).toContain('The check did not see all of scratch')
  })
})

describe('what a check found', () => {
  const view = (over: Partial<Summary>) => renderToStaticMarkup(<RiskView name="Wulver" s={{ ...summary, ...over }} />)
  const nothing = { at_risk_files: 0, at_risk_bytes: 0, folders: [], deadlines: [] }
  it('says that nothing gets deleted only when it saw everything', () => {
    expect(view(nothing)).toContain('Your scratch is safe for now.')
    const part = view({ ...nothing, partial: true, unseen: 'stopped' })
    expect(part).toContain('The check did not see all of scratch')
    expect(part).toMatch(FIRST)
    expect(part).not.toMatch(/safe for now|Nothing in scratch gets deleted/)
    expect(view({ ...nothing, unread_count: 1 })).not.toContain('safe for now')
  })
  it('counts at least so many, and says why', () => {
    expect(view({ partial: true, unseen: 'time' })).toMatch(/At least [\s\S]*ran out of time/)
    expect(view({ partial: true, unseen: undefined })).toMatch(/At least [\s\S]*stopped before it saw every file/)
    expect(view({})).not.toMatch(/At least|did not see|did not read/)
  })
  it('names the folders that it could not read', () => {
    const html = view({ unread_count: 30, unread: Array.from({ length: 30 }, (_, i) => [`d/${i}`, 'Permission denied']) })
    expect(html).toContain('did not read 30 folders or files')
    expect(html).toContain('d/19<')
    expect(html).not.toContain('d/20<')
    expect(html).toContain('and 10 more<')
  })
  it('names another disk in scratch, which it does not search', () => {
    const html = view({ unread_count: 1, unread: [['runs/disk', 'another disk']] })
    expect(html).toMatch(/did not read 1 folder or file[\s\S]*runs\/disk[\s\S]*Another disk\. The check does not search it\./)
  })
})

describe('a copy without a result', () => {
  const none = result({ copied_files: 0, verified: '', notes_path: '' })  // how an empty or unreadable one arrives
  it('says why it failed, and never that anything is safe', () => {
    const why = 'None of the files that the scan found are in /s now. Files that are not in project: 1.'
    expect(ended(progress('failed', why), none)).toMatchObject({ title: 'Your backup did not finish',
      text: `${why} Before you delete anything in scratch, open Backup and copy again.` })
    expect(page(none, progress('failed', why))).toContain(why)
    expect(page(none, progress('failed', why))).not.toMatch(/Done\.|safe in project|Every file/)
  })
  it.each([['unreadable', none], ['not fetched', null]])('%s: is not done', (_, r) => {
    const said = ended(progress('done'), r)
    expect(said.title).toBe('Could not read how your backup ended')
    expect(said.text).toMatch(/^Before you delete anything in scratch/)
  })
  it.each([['unreadable', none], ['not fetched', null]])('%s: the page says so, and what to do', (_, r) => {
    expect(page(r)).not.toMatch(/Done\.|safe in project/)
    expect(page(r)).toContain('Could not read how your backup ended')
    expect(page(r)).toMatch(/Copy again before you delete[\s\S]*Copy again<\//)
  })
  it('ends the reason of rsync with a full stop, and keeps the warning apart from it', () => {
    const p = progress('failed', 'rsync said: No space left on device (28)')
    expect(ended(p, none).text).toContain('device (28). Before you')
    expect(page(none, p)).toContain('device (28).</p>')
    expect(page(none, p)).not.toContain('open Backup')
  })
})

describe('the Slurm job of a copy', () => {
  const row = (name: string, state: string) => renderToStaticMarkup(<table><tbody><JobRow cols={COLUMNS}
    job={{ job_id: '1', name, state, user: 'jdoe', partition: 'general', cpus: '1', mem: '4G', gpu: '', where: '',
      su: '', factor: 1, seconds: 1, limit_seconds: 9, elapsed_text: '1 s', limit_text: '9 s', reason: '',
      cancellable: false, from_app: true } as unknown as Job}
    anyCancel={false} picked={false} onPick={noop} onOpen={noop} onCancel={noop} /></tbody></table>)
  const COPY = 'hpc-hub-backup-copy-copy-20261222-1'
  it('says where to look once it ended', () => {
    expect(row(COPY, 'COMPLETED')).toMatch(FIRST)
    expect(row(COPY, 'RUNNING')).not.toMatch(FIRST)
    expect(row('hpc-hub-backup-copy-dry-20261222-1', 'COMPLETED')).not.toMatch(FIRST)
    expect(row('train', 'COMPLETED')).not.toMatch(FIRST)
  })
  it('does so on the phone and in the notification that a job ended', () => {
    expect(phoneRow).toContain('!LIVE.has(j.state) && jobNote(j.name)')
    expect(watch).toContain('jobNote(jname) || jname')
  })
})

it('every end of a copy is told with these words', () => {
  expect(flow).toContain('const { title, text } = ended(p, r)')
  expect(flow).not.toMatch(/notices\.done/)
  for (const page of [desktop, phone]) {
    expect(page).toContain('end={b.end}')
    expect(page).toContain('copied={b.lastCopy} onCopied={b.openCopy}')
  }
})
