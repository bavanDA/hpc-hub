// The pieces of text a reply is drawn from, read without drawing it: Find counts what is marked in replies that are
// not in the page (chat/findHits.ts), so it reads them as MarkdownView.tsx does, up to where rehypeMarks marks.
import type { Root } from 'hast'
import Markdown from 'react-markdown'

import { CHAT_REMARK, textRuns } from './plugins'
import { texDelims } from './tex'

export function markdownRuns(text: string): string[] {
  let runs: string[] = []
  const collect = () => (tree: Root) => { runs = textRuns(tree); tree.children = [] }
  Markdown({ children: texDelims(text), remarkPlugins: CHAT_REMARK, rehypePlugins: [collect] })
  return runs
}
