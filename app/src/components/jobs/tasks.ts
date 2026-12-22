/** The tasks of an array that wait together, which Slurm lists as one job: "123_[1,3-7%2]" (%2: two at a time) or
 * "123_[1-9:2]". count: how many; list: their numbers as people read them. null for any other id, also one whose list
 * was cut short: the backend (compute/job_ids.py) refuses to cancel that. */
export function arrayTasks(id: string): { count: number; list: string } | null {
  const m = /^\d+_\[([\d,:-]+)(?:%\d+)?\]$/.exec(id)
  if (!m) return null
  let count = 0
  const said: string[] = []
  for (const item of m[1].split(',')) {
    const part = /^(\d+)(?:-(\d+)(?::(\d+))?)?$/.exec(item)
    if (!part) return null
    const first = Number(part[1]), last = Number(part[2] ?? first), step = Number(part[3] ?? 1)
    if (last < first || !step) return null
    const n = Math.floor((last - first) / step) + 1
    count += n
    if (step === 1 || n > 1000) said.push(item)
    else for (let i = first; i <= last; i += step) said.push(String(i))
  }
  return { count, list: said.join(', ') }
}

const SHORT = 24

/** The id for a table or a title: "1802954_[1001,1003,…]" for an array with a long list of tasks. */
export function shortId(id: string): string {
  if (id.length <= SHORT || !id.includes('[')) return id
  const cut = id.lastIndexOf(',', SHORT)
  return cut > id.indexOf('[') ? `${id.slice(0, cut + 1)}…]` : id
}
