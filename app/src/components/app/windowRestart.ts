import { invoke } from '@tauri-apps/api/core'

import { t } from '../../i18n'
import { noted } from '../report/recent'
import { appName } from './name'
import { inTauri } from './platform'

export const restarted = () => t('app.update.restarted', { app: appName() })

/** The window just came back after the process drawing it stopped (window_crash.rs): what to tell you, once. */
export async function restartNote(): Promise<string | null> {
  if (!inTauri) return null
  const back = await invoke<boolean>('window_restarted')
    .catch(noted('Could not ask whether the window restarted', false))
  return back ? restarted() : null
}
