// The window as a person uses it: things are found by the words on them, and only when they are drawn.
import { until } from './webdriver.mjs'

const quoted = (s) => (s.includes("'") ? `"${s}"` : `'${s}'`)

// the innermost element with these words
const has = (words) => {
  const it = `contains(normalize-space(.), ${quoted(words)})`
  return `//body//*[not(self::script or self::style)][${it}][not(*[${it}])]`
}

const LAST_DRAWN = `
  const all = document.evaluate(arguments[0], document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null)
  for (let i = all.snapshotLength - 1; i >= 0; i--) {
    const box = all.snapshotItem(i).getBoundingClientRect()
    if (box.width > 0 && box.height > 0) return all.snapshotItem(i)
  }
  return null`

/** What a person does on the screen: press a button, fill a field, see words. */
export function screen(s) {
  /** The last one that is drawn (a window opened over the page comes last), once it is there. */
  const one = (what, xpath, ms = 15_000) => until(what, async () => {
    const e = await s.run(LAST_DRAWN, xpath)
    return e && Object.values(e)[0]
  }, ms)
  const button = (name) =>
    `//button[not(@disabled) and (normalize-space()=${quoted(name)} or @aria-label=${quoted(name)})]`
  const field = (label) =>
    `//label[.//span[normalize-space()=${quoted(label)}]]//input | //input[@aria-label=${quoted(label)}]`
  return {
    press: async (name, ms) => s.click(await one(`the button "${name}"`, button(name), ms)),
    fill: async (label, value) => s.type(await one(`the field "${label}"`, field(label)), value),
    see: (words, ms) => one(`"${words}" on the screen`, has(words), ms),
    one,
    button,
  }
}
