import type { SizeFix } from '../../types/jobs'

const SHORT: Record<string, string> = { 'cpus-per-task': 'c' }
// sbatch options that take no word after them; the others do when written without "=" (as size_measure.py has them)
const ALONE = new Set(['exclusive', 'hold', 'parsable', 'wait', 'requeue', 'no-requeue', 'test-only', 'overcommit',
  'contiguous', 'use-min-nodes', 'spread-job', 'ignore-pbs', 'quiet', 'verbose', 'get-user-env', 'no-kill', 'help',
  'usage', 'version', 'oversubscribe', 'reboot', 'nice', 'propagate', 'share', 'stepmgr', 'external', 'resv-ports',
  'oom-kill-step', 'consolidate-segments', 'spread-segments'])
// sbatch takes the first letters of a long option when no other starts so: the least it needs for these
const LEAST: Record<string, string> = { 'cpus-per-task': 'cpus-per-t', 'mem-per-cpu': 'mem-per-c' }
const SHORT_ALONE = new Set('HWOQvVhks')

/** The script with hpchub-size's fix put in: memory for the job (in place of memory per core), and cores. */
export function withFix(text: string, fix: SizeFix): string {
  let out = text
  if (fix.mem_gb) out = setDirective(out, 'mem', `${fix.mem_gb}G`, ['mem-per-cpu'])
  if (fix.cpus) out = setDirective(out, 'cpus-per-task', String(fix.cpus))
  return out
}

type Word = { text: string; from: number; to: number }  // without its quotes, and where it is on the line
// with its value; kept: what stays of -Hc8 when -c goes, the options written before it (-H)
type Option = { name: string; from: number; to: number; kept: string }

/** The words of a #SBATCH line as sbatch splits it (get_argument in its opt.c): quotes and \ keep spaces, and an
 * unquoted # starts a comment. */
function words(line: string): Word[] {
  const out: Word[] = []
  let i = '#SBATCH'.length
  while (i < line.length) {
    if (/\s/.test(line[i])) { i++; continue }
    const from = i
    let text = '', quote = ''
    for (; i < line.length && (quote || !/\s/.test(line[i])); i++) {
      const c = line[i]
      if (c === '\\' && i + 1 < line.length) text += line[++i]
      else if (quote) { if (c === quote) quote = ''; else text += c }
      else if (c === '"' || c === "'") quote = c
      else if (c === '#') break
      else text += c
    }
    if (i > from) out.push({ text, from, to: i })
    if (line[i] === '#') break
  }
  return out
}

const longName = (name: string) =>
  Object.keys(LEAST).find((full) => full.startsWith(name) && name.startsWith(LEAST[full])) ?? name
const takesNoWord = (name: string) => [...ALONE].some((full) => full.startsWith(name))

/** The options on a #SBATCH line: --mem=8G, --mem 8G, --mem-per-c=8G, -c 8, -c8, -Hc8 (-H -c8). A value that
 * looks like an option is a value. */
function options(line: string): Option[] {
  const all = words(line), out: Option[] = []
  for (let i = 0; i < all.length; i++) {
    const w = all[i]
    const long = /^--([\w-]+)(=?)/.exec(w.text)
    if (!long && !/^-\w/.test(w.text)) continue
    let at = 1  // the letter that takes the rest of the word, or the last one
    while (!long && SHORT_ALONE.has(w.text[at]) && w.text[at] !== 'k' && at + 1 < w.text.length) at++
    const more = long ? !long[2] && !takesNoWord(long[1]) : at + 1 === w.text.length && !SHORT_ALONE.has(w.text[at])
    if (more && i + 1 < all.length) i++
    out.push({ name: long ? longName(long[1]) : `-${w.text[at]}`, from: w.from, to: all[i].to,
      kept: !long && at > 1 ? w.text.slice(0, at) : '' })
  }
  return out
}

/** The script with `#SBATCH --<flag>=<value>`. The first option that sets it (or one of `also`, which it replaces, as
 * --mem replaces --mem-per-cpu) becomes the new one and the other ones go; everything else on their lines stays. With
 * none, a line goes after the last #SBATCH line, else after #!. Only the lines Slurm reads for this job count: the
 * ones before the first command, and before the second part of a heterogeneous job. */
export function setDirective(text: string, flag: string, value: string, also: string[] = []): string {
  const eol = text.includes('\r\n') ? '\r\n' : '\n'
  const lines = text.split(eol)
  const names = [flag, ...also].flatMap((n) => (SHORT[n] ? [n, `-${SHORT[n]}`] : [n]))
  const option = `--${flag}=${value}`
  const gone = new Set<number>()
  let last = -1, put = false
  for (let i = 0; i < lines.length; i++) {
    const s = lines[i].trim()
    if (s && !s.startsWith('#')) break
    if (/^#SBATCH\s+(het|pack)job\b/i.test(s)) break
    if (/^#SBATCH\b/.test(s)) last = i
    if (!/^#SBATCH\s/.test(lines[i])) continue
    const found = options(lines[i]).filter((o) => names.includes(o.name))
    const keep = put ? -1 : 0  // which of them becomes the new one
    for (let k = found.length - 1; k >= 0; k--) {  // from the end, so the places of the others stay right
      const { from, to, kept } = found[k], line = lines[i]
      lines[i] = k === keep ? line.slice(0, from) + (kept && `${kept} `) + option + line.slice(to)
        : kept ? line.slice(0, from) + kept + line.slice(to) : line.slice(0, from).trimEnd() + line.slice(to)
    }
    if (found.length) put = true
    if (found.length && /^#SBATCH\s*$/.test(lines[i])) gone.add(i)
  }
  if (put) return lines.filter((_, i) => !gone.has(i)).join(eol)
  const at = last >= 0 ? last + 1 : lines[0]?.startsWith('#!') ? 1 : 0
  return [...lines.slice(0, at), `#SBATCH ${option}`, ...lines.slice(at)].join(eol)
}
