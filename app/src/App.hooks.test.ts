// The app stops on React error #300 when a hook comes after a screen that returns early (report from 0.2.8 on
// Windows: the "already open" and first-run screens came after the first render and the page stopped working).
// Read from the source: these unit tests run without a page.
import { describe, expect, it } from 'vitest'

import app from './App.tsx?raw'

const body = app.slice(app.indexOf('export default function App() {'))
const lines = body.slice(0, body.indexOf('\n}\n')).split('\n')
const hook = /^ {2}(const .+ = )?use[A-Z]\w*[(<]/

describe('App', () => {
  it('calls every hook before the screens that return early', () => {
    const firstReturn = lines.findIndex((l) => /^ {4}return \(/.test(l))
    expect(firstReturn).toBeGreaterThan(0)
    expect(lines.slice(0, firstReturn).filter((l) => hook.test(l)).length).toBeGreaterThan(5)
    expect(lines.slice(firstReturn).filter((l) => hook.test(l))).toEqual([])
  })
})
