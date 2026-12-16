// The cluster card's Tools: what tools.research answers (hpc_hub/agents/research.py summary).

/** What uninstalling or signing out of an agent removes and keeps, as paths in your home folder. */
export type AgentLayout = {
  program: string[]  // goes with "Remove the program"
  signin: string[]  // goes with sign-out, or with "...and its sign-in"
  chats: string  // always stays
  stays: string  // what else stays, in words
  logout: string  // its own sign-out command ("codex logout"), or ""
}

export type AgentTool = {
  id: string  // claude, codex, agy, cursor
  name: string
  command: string
  installed: boolean
  native: boolean  // its own installer's copy in ~/.local/bin
  version: string
  update: string  // a newer version its Update installs, or "" (up to date, unknown, or not its own installer's copy)
  signed_in: boolean
  chats: number
  can_uninstall: boolean
  can_sign_out: boolean
  layout: AgentLayout
}

export type Research = {
  cluster: string
  name: string
  checked: number  // seconds
  arch: string
  gh: { installed: boolean; path: string; version: string; signed_in: boolean; user: string; host: string; update: string }
  git: { name: string; email: string; installed: boolean }
  lean: { installed: boolean; version: string; elan: string; toolchain: string }
  uv: { installed: boolean; version: string; update: string }  // update: as AgentTool's
  conda: { found: string[]; home: string; modules: string[] }
  agents: AgentTool[]
}

export type DeviceCode = { code: string; url: string }
export type GhPoll = { state: 'waiting' | 'done' | 'failed'; user?: string; message?: string }
export type GitSuggest = { name: string; email: string; login: string }
export type Removed = { removed: string[]; kept: string[] }
