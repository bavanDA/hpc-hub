// The list says once why no version is saved by itself: git has a filter other than Git LFS'.
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'

import { t } from '../../../../i18n'
import type { GitState } from '../../../../types/history'
import { CommitList } from './CommitList'

const STATE: GitState = {
  root: '/home/jdoe/paper', git_dir: '/home/jdoe/paper/.git', prefix: '', branch: 'main', head: 'a1', upstream: '',
  ahead: 0, behind: 0, fetched: 0, user: 'jdoe', email: '', login: 'jdoe', changes: [], saved: 'cluster', saved_at: 0,
  syncing: false, remotes: [],
}
const drawn = (more: Partial<GitState>, query = '') => renderToStaticMarkup(
  <CommitList state={{ ...STATE, ...more }} commits={[]} saved={[]} sel={{ kind: 'now' }} query={query}
    pulled={new Set()} aside={0} onSelect={() => {}} />)

it('says it with such a filter, once', () => {
  const said = t('latex.history.commitList.noneByItself')
  expect(drawn({ saved_why: 'filter' }).split(said).length).toBe(2)
  expect(drawn({ saved_why: '' })).not.toContain(said)
  expect(drawn({})).not.toContain(said)
})

it('says nothing when saved versions are off', () => {
  expect(drawn({ saved_why: 'filter', saved: 'off' })).not.toContain(t('latex.history.commitList.noneByItself'))
})
