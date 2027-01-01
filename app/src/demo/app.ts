// Demo answers for the app menu, Preferences, links, and upload and download.
import type { Preferences, Profiles } from '../components/app/types'
import { THEMES } from '../theme'

// ?theme=light|dark forces one for design work; otherwise the last pick in this browser
function demoAppearance(): Preferences['appearance'] {
  const asked = new URLSearchParams(location.search).get('theme')
  let last: string | null = null
  try { last = localStorage.getItem('hpchub-appearance') } catch { /* blocked */ }
  const a = asked ?? last
  return THEMES.some((t) => t.id === a) ? a as Preferences['appearance'] : 'system'
}

// ?experimental shows the experimental parts (design work); ?experimental=papers,skills only those
const asked = typeof location !== 'undefined' ? new URLSearchParams(location.search).get('experimental') : null
const trying = (name: string) => asked !== null && (asked === '' || asked.split(',').includes(name))
const prefs: Preferences = { browser_profile: '', chrome_profiles: false,
  experimental_papers: trying('papers'), experimental_skills: trying('skills'), experimental_schedules: trying('schedules'), experimental_several: trying('several'),
  select_to_copy: true, right_click_paste: false, select_everywhere: false, monitor_bar: true, new_terminal: 'node', dictionary: false, beta_updates: false,
  appearance: demoAppearance(),
  text_size: 'normal', mono_font: '', terminal_font_size: 14, code_font_size: 13,
  // ?menubar shows the menu bar from the start (design work); otherwise as in the app, off until turned on
  menu_bar: typeof location !== 'undefined' && new URLSearchParams(location.search).has('menubar') }

const profiles: Profiles = {
  profiles: [
    { folder: 'Default', name: 'Home' },
    { folder: 'Profile 2', name: 'Uni' },
  ],
  default: 'Uni',
}

export const answers: Record<string, unknown> = {
  'browser.profiles': () => (prefs.chrome_profiles ? { ...profiles, default: prefs.browser_profile } : { profiles: [], default: '' }),
  'browser.open': false,
  'preferences.get': () => ({ ...prefs }),
  'app.status': { blocked: false, message: '' },
  'preferences.set': (p: Partial<Preferences>) => {
    if (p.chrome_profiles === false) p = { ...p, browser_profile: '' }  // off means off, as in the backend
    else if (p.browser_profile !== undefined && !(p.chrome_profiles ?? prefs.chrome_profiles)) p = { ...p, browser_profile: prefs.browser_profile }
    return { ...Object.assign(prefs, p) }
  },
  'files.upload': { id: 'demo-up' },
  'files.download': (p: { remote_path: string; local_dir: string; name?: string }) =>
    ({ id: 'demo-down', path: `${p.local_dir}/${p.name || p.remote_path.split('/').pop()}` }),
}
