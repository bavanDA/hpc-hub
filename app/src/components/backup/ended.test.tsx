// People empty scratch on the sentence that a backup is done, so it is said only when every file is in project.
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { CopyResult, Progress } from '../../types/backup'
import type { Job } from '../../types/jobs'
import { COLUMNS } from '../jobs/columns'
import { JobRow } from '../jobs/JobRow'
import phoneRow from '../../../../mobile/src/parts/jobs/JobList.tsx?raw'
import watch from '../app/watch.ts?raw'
import { DoneView } from './DoneView'
import { ended } from './ended'
import desktop from './BackupFlow.tsx?raw'
import phone from '../../../../mobile/src/parts/backup/Backup.tsx?raw'
import flow from './useBackup.ts?raw'

vi.mock('../../rpc', () => ({ call: vi.fn(), on: () => () => {} }))
vi.mock('../clusters/store', () => ({ useClusters: () => ({ clusters: [], sessions: {} }) }))

const FIRST = /[Bb]efore you delete anything in scratch/
const progress = (state: 'done' | 'failed', detail = '') => ({ state, detail }) as Progress
const result = (over: Partial<CopyResult> = {}): CopyResult => ({ copied_files: 8, bytes: 80, verified: 'checksum',
  mismatches: 0, busy: [], failed: [], differ: [], gone: [], notes_path: '/p/from-scratch/BACKUP-NOTES.md', ...over })
const noop = () => {}
const page = (r: CopyResult, p = progress('done')) => renderToStaticMarkup(<DoneView cluster="c" result={r} progress={p}
  onOpen={noop} onWeekly={noop} onAgain={noop} />)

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

describe('a copy without a result', () => {
  const none = result({ copied_files: 0, verified: '', notes_path: '' })  // how an empty or unreadable one arrives
  it('says why it failed, and never that anything is safe', () => {
    const why = 'None of the files that the scan found are in /s now. Files that are not in project: 1.'
    expect(ended(progress('failed', why), none)).toEqual({ title: 'Your backup did not finish',
      text: `${why} Before you delete anything in scratch, open Backup and copy again.` })
    expect(page(none, progress('failed', why))).toContain(why)
    expect(page(none, progress('failed', why))).not.toMatch(/Done\.|safe in project|Every file/)
  })
  it.each([['unreadable', none], ['not fetched', null]])('%s: is not done', (_, r) => {
    const said = ended(progress('done'), r)
    expect(said.title).toBe('Your backup did not finish')
    expect(said.text).toMatch(/^Before you delete anything in scratch/)
  })
  it('does not call an unreadable one done on the page', () => expect(page(none)).not.toMatch(/Done\.|safe in project/))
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
    expect(page).toContain('progress={b.progress}')
    expect(page).toContain('onCopied={b.copied ? b.openCopy : undefined}')
  }
})
