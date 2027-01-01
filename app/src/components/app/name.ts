// A test build of a branch is an app of its own beside the installed one (app/src-tauri/src/testapp.rs): its name says so.
import { t } from '../../i18n'

export const TEST_APP = import.meta.env.VITE_TEST_APP === '1'
export const appName = () => (TEST_APP ? `${t('app.name')} Test` : t('app.name'))
