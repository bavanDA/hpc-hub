import { useState } from 'react'

import { t } from '../../i18n'
import { call } from '../../rpc'
import { getAppearance, type Appearance } from '../../theme'
import { ReportLink } from '../report/ReportLink'
import { Button } from '../ui/Button'
import { ThemePicker } from './ThemePicker'

/** The first screen of the first start: how HPC Hub looks. The theme shows as you pick it, and is kept in app.toml
 * as a pick in Settings is (2026-12-06, the owner: the installation should ask for the theme first). */
export function ThemeStep({ onDone }: { onDone: () => void }) {
  const [picked, setPicked] = useState<Appearance>(getAppearance)
  const [error, setError] = useState('')
  const pick = (appearance: Appearance) => {
    setPicked(appearance)
    setError('')
    call('preferences.set', { appearance }).catch((e: Error) => setError(e.message))
  }
  return (
    <div className="flex h-full flex-col items-center justify-center gap-8 overflow-auto p-8">
      <div className="text-center">
        <h1 className="text-2xl font-bold">{t('app.welcome.look')}</h1>
        <p className="mt-2 text-dim">{t('app.welcome.lookNote')}</p>
      </div>
      <div className="w-full max-w-[640px]">
        <ThemePicker value={picked} onChange={pick} />
      </div>
      {error && <p className="text-bad">{error} <ReportLink className="ml-1" error={error} /></p>}
      <div className="flex w-full max-w-[640px] items-center justify-between gap-4">
        <p className="text-sm text-dim">{t('app.welcome.later')}</p>
        <Button kind="primary" pill onClick={onDone}>{t('common.continue')}</Button>
      </div>
    </div>
  )
}
