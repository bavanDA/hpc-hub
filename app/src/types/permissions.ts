/** id: what the app compares ("own" for the commands you added; missing from an older backend); title and note
 * come in the app's language. */
export type CommandGroup = { id?: string; title: string; note: string; commands: string[] }

export type LockConfig = { minutes: number; tries: number; logout: boolean; scancel: boolean }

export type LockStatus = {
  set_up: boolean
  locked: boolean  // too many wrong codes
  config: Partial<LockConfig>
  open: number  // sessions open now
  log: string[]  // newest first
}

export type ClaudePermissions = {
  name: string
  allowed: string[]
  custom: string[]  // allowed commands that are in no group
  trash: boolean
  own_files?: { file: string; note: string }[]  // HPC Hub's files you changed: they stay; missing from an older backend
  ask: string[]
  accept_edits: boolean
  groups: CommandGroup[]
  asks: { key: string; label: string; hint?: string }[]
  lock: LockStatus
}

export type LockSetup = { id: string; key: string; qr: string }
