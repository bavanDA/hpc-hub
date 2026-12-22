// Reset and Uninstall, as the window asks the backend for them (hpc_hub/api/methods/reset.py).

export const REMOVE_MS = 60_000
export const PERMISSION_MS = 300_000  // more, when it asks the system for permission (backend: ELEVATED_SECONDS)

/** p, or an Error saying what after ms. */
export const within = <T,>(p: Promise<T>, ms: number, what: string) =>
  Promise.race([p, new Promise<T>((_, no) => setTimeout(() => no(new Error(what)), ms))])

type Call = <T>(method: string, params?: Record<string, unknown>) => Promise<T>

/** First what may ask for permission, then, only while this still waits, the removal, which goes ahead once the window
 * has quit. Throws when it failed, was refused or gave no answer in time: the backend then removes nothing, whatever
 * is answered later. */
export async function removeHub(call: Call, method: 'app.reset' | 'app.uninstall', params: Record<string, unknown>,
  asks: boolean, noAnswer: string) {
  try {
    const { ready } = await within(call<{ ready: number }>(method, params), REMOVE_MS + (asks ? PERMISSION_MS : 0), noAnswer)
    await within(call('app.remove', { ready }), REMOVE_MS, noAnswer)
  } catch (e) {
    call('app.remove_stop').catch(() => {})  // quiet: rpc.ts keeps it; with the window open the remover stops by itself
    throw e
  }
}
