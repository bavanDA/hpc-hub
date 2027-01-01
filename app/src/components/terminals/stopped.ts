import type { ToastOptions } from '../useToast'

/** What terminals.stop answers. note: what to say of a session that had ended already, with its job; "" for nothing.
 *  null: from an app of before it had one. */
export type Stopped = { note: string } | null

/** After a Stop that went through: its note, on the desktop and on the phone. */
export function sayStopped(toast: (text: string, options?: ToastOptions) => unknown, got: unknown): void {
  const note = (got as Stopped)?.note
  if (note) toast(note)
}
