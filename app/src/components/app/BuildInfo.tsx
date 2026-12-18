import { ShieldCheck } from 'lucide-react'

import { t } from '../../i18n'
import { EButton } from '../e/EButton'
import { openLink } from './openLink'

// GitHub's build records of the release files (.github/workflows/build.yml attests each one)
export const BUILD_RECORD = 'https://github.com/bavanDA/hpc-hub/attestations'
// the short commit the window was built from (vite.config.ts); '' when the build had no git
export const BUILD_COMMIT: string = import.meta.env.HPC_HUB_COMMIT ?? ''

/** About: the commit the build came from, when known, and the link to the release files' build records. */
export function BuildInfo({ commit }: { commit: string }) {
  return (
    <div className="flex flex-wrap items-center justify-center gap-2 text-sm text-dim">
      {commit && <span className="font-mono">{t('app.about.commit', { commit })}</span>}
      <EButton kind="quiet" small icon={ShieldCheck} onClick={() => { void openLink(BUILD_RECORD) }}>
        {t('app.about.buildRecord')}</EButton>
    </div>
  )
}
