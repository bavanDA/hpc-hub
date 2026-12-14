// pdf.js never turns a PDF's content into code to run (eval / new Function): a PDF from anywhere is data only.
import { expect, it } from 'vitest'

import engine from './engine.ts?raw'

it('opens PDFs with eval off', () => {
  expect(engine).toMatch(/getDocument\(\{[^}]*isEvalSupported: false/)
})
