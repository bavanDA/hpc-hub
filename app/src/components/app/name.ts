// A build of another branch than main is an app of its own beside the installed one (app/src-tauri/src/testapp.rs): its
// name says so. The builds of dev update themselves from the dev-build release (.github/workflows/dev-app.yml); one of a
// pull request stays as it is.
import { t } from '../../i18n'

export const TEST_APP = import.meta.env.VITE_TEST_APP === '1'
export const DEV_UPDATES = TEST_APP && import.meta.env.VITE_DEV_UPDATES === '1'
export const appName = () => (TEST_APP ? `${t('app.name')} Dev` : t('app.name'))
