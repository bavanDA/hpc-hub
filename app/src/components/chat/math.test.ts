// An agent's reply, as the chat draws it (the Markdown page's renderer, look "chat"). These were the old home-made
// renderer's tests (blocks, inline, TeX), kept as what the reply looks like now.
// 2026-11-30 report: ChatGPT's math showed as typed, "\(3/4\)" and "\(4/3\)" in a table. LaTeX in a reply is drawn.
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { MarkdownView } from '../markdown/MarkdownView'

// from disk: Vitest empties CSS imports. By a name, not `import 'node:fs'`: see app/textWrap.test.ts
const NODE_FS = 'node:fs'
const fs: { readFileSync(path: URL, encoding: 'utf8'): string } = await import(/* @vite-ignore */ NODE_FS)
const css = fs.readFileSync(new URL('../markdown/markdown.css', import.meta.url), 'utf8')

vi.mock('../../rpc', () => ({ call: vi.fn() }))  // the backend needs a window
vi.mock('../app/platform', () => ({ inTauri: false, isMac: false }))

/** React's escapes back to characters, in one pass: "&amp;lt;" is the text "&lt;", not "<". */
const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', '#x27': "'" }
const unescapeHtml = (s: string) => s.replace(/&(amp|lt|gt|quot|#x27);/g, (_, e: string) => ENTITIES[e])

const reply = (text: string, find = '') =>
  renderToStaticMarkup(createElement(MarkdownView, { text, look: 'chat', find, onSpot: () => {} }))
/** The TeX of each formula drawn, inline (I) or display (D). */
const math = (html: string) => [...html.matchAll(/<span class="katex(-display)?">(?:<span class="katex">)?.*?<annotation encoding="application\/x-tex">(.*?)<\/annotation>/g)]
  .map((m) => [m[1] ? 'D' : 'I', unescapeHtml(m[2])])
/** The text of the page, without tags. */
const plain = (html: string) => unescapeHtml(html
  .replace(/<span class="katex[\s\S]*?<\/annotation>[\s\S]*?(?=<\/p>|<\/td>|<\/div>|$)/g, '[math]')
  .replace(/<[^>]+>/g, ''))

describe('math inside a line', () => {
  it('\\( … \\) is math, as Codex writes it', () => {
    expect(math(reply('picks the first with probability \\(3/4\\) and the second'))).toEqual([['I', '3/4']])
    expect(math(reply('\\(\\frac{1}{p(x)}\\)'))).toEqual([['I', '\\frac{1}{p(x)}']])
  })
  it('$ … $ is math, as Claude writes it', () => {
    expect(math(reply('the estimate $\\hat{N} = 1/p$ is unbiased'))).toEqual([['I', '\\hat{N} = 1/p']])
    expect(math(reply('$x$.'))).toEqual([['I', 'x']])
  })
  it('money, shell variables and an escaped $ stay as written', () => {
    for (const t of ['It costs $5 and $10 a month', 'between $5.50, or $6', 'echo $HOME/$USER', 'cd $SCRATCH and $HOME',
      'price: $20$30']) {
      const html = reply(t)
      expect(math(html)).toEqual([])
      expect(plain(html)).toBe(t)
    }
    expect(plain(reply('a literal \\$x\\$ here'))).toBe('a literal $x$ here')
  })
  it('text that looks like an escape stays as written (the helper reads it in one pass)', () => {
    expect(plain(reply('type `&lt;b&gt;` and `&amp;`'))).toBe('type &lt;b&gt; and &amp;')
  })
  it('math in a table cell and inside bold is math too', () => {
    const html = reply('| Path | Chance |\n|---|---|\n| First | \\(3/4\\) |')
    expect(html).toContain('<table>')
    expect(math(html)).toEqual([['I', '3/4']])
    expect(reply('**one over \\(p\\)**')).toMatch(/<strong>one over <span class="katex">/)
  })
  it('code is never math', () => {
    const html = reply('run `echo $A $B` then \\(x\\)')
    expect(html).toContain('<code>echo $A $B</code>')
    expect(math(html)).toEqual([['I', 'x']])
    expect(math(reply('```\n\\[ not math \\]\n```'))).toEqual([])
    expect(reply('```\n\\[ not math \\]\n```')).toContain('\\[ not math \\]')
  })
})

describe('math on lines of its own', () => {
  it('\\[ … \\] and $$ … $$ are display blocks, also over several lines', () => {
    const html = reply('So\n\\[\n\\mathbb{E}[X] = \\sum_p 1\n\\]\nfor every path.')
    expect(math(html)).toEqual([['D', '\\mathbb{E}[X] = \\sum_p 1']])
    expect(plain(html)).toMatch(/^So\s*\[math\]\s*for every path\.$/)
    expect(math(reply('$$a^2 + b^2$$'))).toEqual([['D', 'a^2 + b^2']])
    expect(math(reply('\\[x = 1\\]'))).toEqual([['D', 'x = 1']])
  })
})

describe('drawing it', () => {
  it('bad TeX shows as typed instead of breaking the chat', () => {
    expect(reply('$\\frac{1}{$ and more')).toContain('\\frac{1}{')
  })
  it('never takes HTML or links from the reply', () => {
    expect(reply('$\\href{javascript:alert(1)}{x}$')).not.toContain('href="javascript')
    expect(reply('$<img src=x onerror=alert(1)>$')).not.toContain('<img')
    expect(reply('<img src=x onerror=alert(1)>')).not.toContain('<img')
    expect(plain(reply('<img src=x onerror=alert(1)>'))).toBe('<img src=x onerror=alert(1)>')
  })
})

describe('text', () => {
  it('splits code fences from prose', () => {
    const html = reply('Run this:\n```bash\nsbatch job.sh\n```\nThen wait.')
    expect(html).toMatch(/<p>Run this:<\/p>[\s\S]*<pre><code class="language-bash">sbatch job.sh\n<\/code><\/pre>[\s\S]*<p>Then wait.<\/p>/)
    expect(html).toContain('aria-label="Copy the code"')
  })
  it('bold and code inside a line', () => {
    expect(reply('Ask for **50 GB**, not `--mem=32G`.')).toContain('<p>Ask for <strong>50 GB</strong>, not <code>--mem=32G</code>.</p>')
  })
  it('keeps the lines the agent broke (a paragraph is drawn pre-wrap)', () => {
    expect(reply('one\ntwo')).toContain('<p>one\ntwo</p>')
  })
})

describe('Persian and Arabic in a reply', () => {
  it('read from the right, block by block; the rest is as it was', () => {
    expect(reply('حافظه تمام شد\n\nDone.')).toContain('<p dir="auto">حافظه تمام شد</p>\n<p>Done.</p>')
    const list = reply('- **اول** جدول را بخوان\n- بعد `run.sh`')
    expect(list).toContain('<ul dir="rtl">')
    // "auto" on the box itself would not see its paragraph, so its bar stayed on the left
    expect(reply('> سلام\n>\n> run it')).toMatch(/<blockquote dir="rtl">\s*<p dir="auto">سلام<\/p>\s*<p dir="auto">run it<\/p>/)
    expect(reply('| نام |\n|---|\n| a |')).toMatch(/<th dir="auto">نام<\/th>[\s\S]*<td>a<\/td>/)
    expect(reply('- run سلام')).toContain('<ul>')
  })
  // "--force" was drawn as "force--", "/home/u/proj/job.sh" as "home/u/proj/job.sh/"
  it('commands, paths and dates in it stay as they are written, from the left', () => {
    expect(css).toMatch(/\.md-chat code, \.md-chat a\[data-spot\] \{ direction: ltr; unicode-bidi: isolate; \}/)
    expect(reply('با --force اجرا کن')).toContain('<p dir="auto">با <bdi dir="ltr">--force</bdi> اجرا کن</p>')
    expect(reply('- تا 2026-12-22 بماند')).toContain('<bdi dir="ltr">2026-12-22</bdi>')
    expect(reply('اول cat /home/u/a.txt را بزن')).toMatch(/<bdi dir="ltr">cat <a [^>]*>\/home\/u\/a.txt<\/a><\/bdi> را/)
    expect(reply('ببین cat /home/u/a.txt.')).toMatch(/<bdi dir="ltr">cat <a [^>]*>\/home\/u\/a.txt<\/a><\/bdi>\./)
    expect(reply('ببین https://x.org/a/ را')).toMatch(/<a [^>]*dir="ltr"[^>]*>https:\/\/x.org\/a\/<\/a> را/)
    expect(reply('با **-n 4** بزن')).toContain('<strong><bdi dir="ltr">-n 4</bdi></strong>')
    expect(reply('Slurm را ببین')).not.toContain('<bdi')
    expect(reply('Use --force here')).not.toContain('<bdi')
  })
})

describe('tables and headings in what an agent writes', () => {
  // 2026-11-18: a status table showed as raw | pipes in the chat view (owner's screenshot)
  it('a table becomes a header and rows, between its paragraphs', () => {
    const html = reply('Partly. Here is the state:\n\n| | status |\n|---|---|\n| **main agent** | paused, waiting |\n| Slurm jobs | only your `hpc-hub` job |\n\nSo nothing runs.')
    expect(html).toMatch(/<p>Partly. Here is the state:<\/p>\s*<div class="md-table"><table>/)
    expect(html).toContain('<th>status</th>')
    expect(html).toContain('<td><strong>main agent</strong></td><td>paused, waiting</td>')
    expect(html).toContain('<td>only your <code>hpc-hub</code> job</td>')
    expect(html).toMatch(/<\/table><\/div>\s*<p>So nothing runs.<\/p>/)
  })
  it('a | inside code or escaped stays in its cell', () => {
    expect(reply('| a | b |\n|---|---|\n| `x\\|y` | c \\| d |')).toContain('<td><code>x|y</code></td><td>c | d</td>')
  })
  it('pipes without a rule line are just text, and headings are found', () => {
    expect(reply('a | b | c')).toBe('<div class="md md-chat "><p>a | b | c</p></div>')
    expect(reply('## Next steps\nRun it.')).toContain('<h2>Next steps</h2>\n<p>Run it.</p>')
  })
})

const urls = (html: string) => [...html.matchAll(/data-url="([^"]*)"/g)].map((m) => m[1].replace(/&amp;/g, '&'))
const spots = (html: string) => [...html.matchAll(/data-spot="([^"]*)"/g)].map((m) => JSON.parse(m[1].replace(/&quot;/g, '"')))

describe('links in what an agent writes', () => {
  // 2026-11-18: links in the chat view didn't open, and copying from it was hard (owner's report)
  it('a bare link is a link, without the full stop after it', () => {
    const html = reply('See https://example.edu/docs.')
    expect(urls(html)).toEqual(['https://example.edu/docs'])
    expect(html).toMatch(/>https:\/\/example.edu\/docs<\/a>\.<\/p>/)
  })
  it('a Markdown link shows its words and opens its address', () => {
    const html = reply('Read [the guide](https://example.edu/guide) first')
    expect(urls(html)).toEqual(['https://example.edu/guide'])
    expect(html).toContain('>the guide</a> first')
  })
  it('a link in parentheses or with a query keeps exactly its address', () => {
    expect(urls(reply('(https://example.edu/a?x=1&y=2)'))).toEqual(['https://example.edu/a?x=1&y=2'])
  })
  it('a link inside code stays code, and only http(s) and mail links count', () => {
    expect(urls(reply('`curl https://example.edu`'))).toEqual([])
    const bad = reply('[x](javascript:alert(1)) file:///etc/passwd [y](data:text/html,hi)')
    expect(urls(bad)).toEqual([])
    expect(bad).not.toMatch(/href="(javascript|file|data):/)
  })
  it('several links, bold and code in one line keep their order', () => {
    const html = reply('**Job** `1606` at https://a.example and https://b.example')
    expect(urls(html)).toEqual(['https://a.example', 'https://b.example'])
    expect(html.indexOf('<strong>Job')).toBeLessThan(html.indexOf('<code>1606'))
  })
  it('links work inside table cells and headings too', () => {
    expect(urls(reply('| job | log |\n|---|---|\n| 1606 | https://example.edu/log |'))).toEqual(['https://example.edu/log'])
    expect(urls(reply('## See https://example.edu/h'))).toEqual(['https://example.edu/h'])
  })
})

// 2026-11-29 reports: a path in the agent's reply ("I put the file at ...") is a link that opens it in Code
describe('paths in a reply', () => {
  it('a plain path is a link to it, with its line', () => {
    expect(spots(reply('fails at src/app.py:42.'))).toEqual([{ path: 'src/app.py', line: 42 }])
    expect(spots(reply('Saved to /home/jdoe/a.txt.'))).toEqual([{ path: '/home/jdoe/a.txt' }])
    expect(reply('Saved to /home/jdoe/a.txt.')).toMatch(/>\/home\/jdoe\/a.txt<\/a>\.<\/p>/)
  })
  it('a whole `code` piece can be a path, a bare name only with a file extension', () => {
    expect(spots(reply('Wrote `src/app.py:3`'))).toEqual([{ path: 'src/app.py', line: 3 }])
    expect(spots(reply('`train.py`'))).toEqual([{ path: 'train.py' }])
    expect(spots(reply('`os.path.join` `math.log` `sbatch run.slurm` `--mem=32G`'))).toEqual([])
  })
  it('a markdown link to a file is a path', () => {
    expect(spots(reply('[app.py](src/app.py#L12)'))).toEqual([{ path: 'src/app.py', line: 12 }])
  })
  it('never part of an address, nor a Windows path', () => {
    expect(spots(reply('See https://example.edu/a/b.py.'))).toEqual([])
    expect(spots(reply('C:\\Users\\jdoe\\app.py'))).toEqual([])
  })
  // 2026-11-29 report: Claude wrote the page's path as **`/scratch/.../page.html`** and it was not a link
  it('a path inside bold is a bold link, the words around it stay bold', () => {
    const html = reply('The page is ready: **`/scratch/jdoe/.claude/worktrees/draft-a/docs/results.html`**')
    expect(spots(html)).toEqual([{ path: '/scratch/jdoe/.claude/worktrees/draft-a/docs/results.html' }])
    expect(html).toMatch(/<strong><a [^>]*data-spot/)
    expect(reply('**Saved to reports/out.html now**')).toMatch(/<strong>Saved to <a [^>]*>reports\/out.html<\/a> now<\/strong>/)
  })
})

describe('finding in a reply (Ctrl+F)', () => {
  it('marks what you look for in text, code and tables, any case, never inside math', () => {
    const html = reply('Run **sbatch** now\n\n```\nsbatch job.sh\n```\n\n| a |\n|---|\n| SBATCH |\n\n$sbatch$', 'sbatch')
    expect(html.match(/<mark class="chat-hit/g)).toHaveLength(3)
    expect(math(html)).toEqual([['I', 'sbatch']])
  })
})
