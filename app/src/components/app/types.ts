type ChromeProfile = { folder: string; name: string }

/** Chrome profiles to open links in, and the default one ("" is the system browser). */
export type Profiles = { profiles: ChromeProfile[]; default: string }

export type Preferences = { browser_profile: string; chrome_profiles: boolean; experimental_papers: boolean; experimental_skills: boolean
  experimental_schedules: boolean; select_to_copy: boolean; right_click_paste: boolean; select_everywhere: boolean; monitor_bar: boolean; dictionary: boolean
  menu_bar: boolean  // Windows and Linux: File, Edit, View, Go and Help across the top (off by default)
  appearance: import('../../theme').Appearance; beta_updates: boolean
  // the window's text size, and the font and sizes of terminals and code (fonts.ts)
  text_size: import('../../fonts').TextSize; mono_font: string; terminal_font_size: number; code_font_size: number
  // what a cluster card's VPN only connects: HPC Hub's own VPN (no administrator) or the computer's (VpnOnlyChoice)
  vpn_only_for: import('./vpnOnly').VpnOnlyFor }

/** The part of the preferences that fonts.ts shows. */
export const fontsOf = (p: Preferences): import('../../fonts').Fonts =>
  ({ text_size: p.text_size, mono_font: p.mono_font, terminal_font_size: p.terminal_font_size, code_font_size: p.code_font_size })

/** The experimental parts, each turned on by itself in Settings: the Papers page, the Skills and the Scheduled tabs
 *  of Agents. */
export type Experiments = { papers: boolean; skills: boolean; schedules: boolean }
export const NO_EXPERIMENTS: Experiments = { papers: false, skills: false, schedules: false }
export const experimentsOf = (p: Preferences): Experiments =>
  ({ papers: p.experimental_papers, skills: p.experimental_skills, schedules: p.experimental_schedules })
