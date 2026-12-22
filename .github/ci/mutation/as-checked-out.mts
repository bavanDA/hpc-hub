// Which file's text an import asks for (vitest.config.mjs). Apart from it, so the app's tests can call it
// (app/mutation.test.ts): the config itself reads Vite and the app's config from app/.stryker-ci.
import { isAbsolute, join, relative, sep } from 'node:path'

const RAW = /(^|&)raw(&|=|$)/ // ?raw, on its own or among others (?import&raw, ?raw&v=1, ?raw=)

/** The copy to read for this import, or '' when it is not the text of a file in src (app/src). */
export function asCheckedOut(id: string, copy: string, src: string): string {
  const at = id.indexOf('?')
  if (at < 0 || !RAW.test(id.slice(at + 1))) return ''
  const inside = relative(src, id.slice(0, at))
  if (!inside || inside === '..' || inside.startsWith(`..${sep}`) || isAbsolute(inside)) return ''
  return join(copy, inside)
}
