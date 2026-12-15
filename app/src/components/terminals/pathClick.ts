// A file's path clicked in a terminal (makeTab.ts's links): the view showing that tab opens it (TerminalView.tsx).
const showing = new Map<string, (path: string) => void>()

/** fn gets the paths clicked in tab key from now on; the returned function stops that. */
export function onPathClick(key: string, fn: (path: string) => void): () => void {
  showing.set(key, fn)
  return () => { if (showing.get(key) === fn) showing.delete(key) }
}

export const clickPath = (key: string, path: string) => showing.get(key)?.(path)
