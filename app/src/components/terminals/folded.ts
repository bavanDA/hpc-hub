// The clusters folded away, in the Sessions list and on the Clusters page (each its own list); kept on this computer.
import { useState } from 'react'

type List = 'hpchub-folded-sessions' | 'hpchub-folded-clusters'

function read(key: List): string[] {
  try {
    const got: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    return Array.isArray(got) ? got.filter((x) => typeof x === 'string') : []
  } catch { /* quiet: storage blocked */ return [] }
}

export function useFolded(cluster: string, key: List = 'hpchub-folded-sessions'): [boolean, () => void] {
  const [on, setOn] = useState(() => read(key).includes(cluster))
  const flip = () => {
    const others = read(key).filter((x) => x !== cluster)
    try { localStorage.setItem(key, JSON.stringify(on ? others : [...others, cluster])) } catch { /* quiet: storage blocked, so it is only not kept */ }
    setOn(!on)
  }
  return [on, flip]
}
