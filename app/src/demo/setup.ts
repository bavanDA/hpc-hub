// Demo data for the first start and Settings' cluster list. ?welcome=1 shows the welcome screen; ?noclusters is
// the app after its Skip (clusters.ts)
import { t } from '../i18n'

const choices = [
  { id: 'wulver', name: 'Wulver (NJIT)', short: 'Wulver', org: 'NJIT', host: 'wulver.njit.edu', vpn: true, second_factor: 'duo' },
  { id: 'yale', name: 'Yale Bouchet', short: 'Yale', org: 'Yale', host: 'bouchet.ycrc.yale.edu', vpn: true, second_factor: 'duo' },
  { id: 'sdsc', name: 'SDSC Expanse', short: 'SDSC', org: 'SDSC', host: 'login.expanse.sdsc.edu', vpn: false, second_factor: 'code' },
  { id: 'delta', name: 'NCSA Delta', short: 'Delta', org: 'NCSA', host: 'login.delta.ncsa.illinois.edu', vpn: false, second_factor: 'duo' },
]

export const answers: Record<string, unknown> = {
  'setup.status': () => ({ first_run: new URLSearchParams(location.search).has('welcome'),
    chosen: new URLSearchParams(location.search).has('noclusters') ? [] : ['wulver', 'yale', 'sdsc'], choices }),
  'setup.choose': ({ ids }: { ids: string[] }) => ({ first_run: false, chosen: ids, choices }),
  // ?notice: a damaged settings file, as told at the start
  'setup.notices': () => new URLSearchParams(location.search).has('notice')
    ? [t('backend.settingsFile.restored', { file: 'clusters.toml', kept: '~/.config/hpc-hub/clusters.toml.damaged' })] : [],
  'setup.notices_seen': () => null,
  'setup.skip': () => ({ first_run: false, chosen: [], choices }),
}
