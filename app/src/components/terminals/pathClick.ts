// A file's path clicked in a terminal (makeTab.ts's links): the view showing that tab opens it (TerminalView.tsx).
const showing = new Map<string, (path: string) => void>()

/** fn gets the paths clicked in tab key from now on; the returned function stops that. */
export function onPathClick(key: string, fn: (path: string) => void): () => void {
  showing.set(key, fn)
  return () => { if (showing.get(key) === fn) showing.delete(key) }
}

/** A click in tab key: only the function that tab's view gave onPathClick runs. The key holds a cluster's session
 * name, so it is looked up in the Map (never on an object, where "constructor" or "__proto__" would find something). */
export function clickPath(key: string, path: string): void {
  const fn = showing.get(key)
  if (typeof fn === 'function') fn(path)
}
