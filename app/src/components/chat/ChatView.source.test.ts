// The chat view's wiring, read from its source (these unit tests run without a page to draw in).
import { describe, expect, it } from 'vitest'

import { en } from '../../i18n'

import tab from '../terminals/makeTab.ts?raw'
import tauriConf from '../../../src-tauri/tauri.conf.json?raw'
import view from './ChatView.tsx?raw'
import pics from './pictures.tsx?raw'
import chatTitle from './ChatTitle.tsx?raw'
import terminalView from '../terminals/TerminalView.tsx?raw'
import code from '../markdown/CodeBlock.tsx?raw'
import page from '../markdown/MarkdownView.tsx?raw'

const words = en.terminals.chat.view

describe('a scroll to the top reads what came before; a button leads back to the end', () => {
  // 2026-12-15: "if the user scrolls up, it should fetch the previous chats" and "there should be a button for get
  // to the bottom"
  it('asks for the earlier messages near the top, once at a time, and keeps its place as they come in above', () => {
    expect(view).toContain("if (up && el.scrollTop < 120 && state.start > 0 && !readingBack) void earlier()  // at the top: what came before")
    expect(view).toContain('{state.trimmed && <div data-earlier ')  // the note stays at the top: never the row kept
    expect(view).toContain('overscroll-contain [overflow-anchor:none]')  // the web view must not adjust as well
    expect(view).toContain('seen.current = history(seen.current, state.older)')  // read back: no rise
  })

  it('says to scroll up for more while there is more, and reads it in', () => {
    expect(view).toContain("state.start > 0 ? t(readingBack ? 'terminals.chat.view.earlierReading' : 'terminals.chat.view.earlierScroll')")
    expect(words.earlierScroll).toBe('Scroll up for earlier messages')
    expect(words.earlierReading).toBe('Reading earlier messages…')
  })

  it('the button shows whenever you are away from the end, and says what it leads to', () => {
    expect(view).toContain('{(below || away) && (')
    expect(view).toContain('setAway(!atEnd.current)')
    expect(view).toContain("const endLabel = t(below ? 'terminals.chat.view.newMessages' : 'terminals.chat.view.toEnd')")
    expect(words.toEnd).toBe('Back to the end')
  })

})

describe('the chat view can be read, copied and followed', () => {
  // 2026-11-18: the app turns selection off everywhere, and the chat never turned it back on (owner's report)
  it('its conversation can be selected', () => {
    expect(view).toMatch(/ref=\{list\}[^>]*select-text/)
  })
  it("Claude's replies and code blocks have a Copy button", () => {
    expect(view).toContain('<CopyButton text={text}')
    expect(code).toContain('copyText(code)')
    expect(code).toContain("aria-label={t('code.markdown.copyCode')}")
  })
  // 2026-11-29 reports: a path in a reply opens in Code, on the chat's cluster and from its folder
  it('a path in a reply is a link that opens it in Code', () => {
    expect(view).toContain('<MarkdownView text={text} look="chat" source={source} find={mayHold(text, q) ? q : \'\'} phone={phone} onSpot={open} />')
    expect(page).toContain('onClick={go(() => onSpot(s))}')
    expect(view).toContain('opening.current = { cluster: tab.cluster, cwd: state.cwd, go, toast }')
    expect(view).toContain('openSpot(o.cluster, o.cwd, s, o.go')
  })
  it('a link opens in the browser the app uses for links, not inside the window', () => {
    expect(page).toContain("onClick={go(() => void (to.kind === 'web' ? openLink(to.url) : openSystem(to.url)))}")
  })
})

describe('a picture pasted into the message box', () => {
  // 2026-12-06 report: a screenshot pastes into ChatGPT's or Claude's own box, and here nothing happened
  it('goes up to the cluster and its path into the message', () => {
    expect(view).toContain('onChange={(e) => setDraft(e.target.value)} onPaste={onPaste}')
    expect(view).toContain("call<string>('terminals.paste_image', { cluster: tab.cluster, data, kind: blob.type })")
    expect(view).toContain('rememberPicture(tab.cluster, path, url)')
    expect(view).toContain('const said = withPics ? withPictures(text, pics.map((x) => x.path ?? \'\')) : text.trim()')
  })
  it("asks the system's clipboard when the paste itself brings nothing", () => {
    expect(view).toContain('else if (mayHoldPicture(e.clipboardData)) void readImage()')
  })
})

describe('your pictures, small, with a click to see them whole', () => {
  // 2026-12-06, the owner: the path in the box looked bad, "so she can click on it and see what she pasted"
  it('wait above the box, and show in your messages in place of their paths', () => {
    expect(view).toContain('{pics.map((x) => <Thumb key={x.id}')
  })
  it('as data: addresses, the only kind the app shows besides its own files', async () => {
    // 2026-12-06: a blob: address showed only "Pasted picture" in the app (its CSP), though it showed in a browser
    const conf = JSON.parse(tauriConf) as { app: { security: { csp: string } } }
    const img = conf.app.security.csp.split(';').map((x) => x.trim()).find((x) => x.startsWith('img-src')) ?? ''
    expect(img.split(/\s+/)).toContain('data:')
    expect(img).not.toContain('blob:')
    expect(view).toContain('const url = pictureUrl(blob.type, data)')
    expect(view).not.toContain('createObjectURL')
  })
  it('whole, with nothing but the picture: never its file name (2026-12-06 owner: "why do you show the name")', async () => {
    expect(pics).toContain('<Whole src={src} onClose={() => setOpen(false)} />')
    expect(pics).not.toMatch(/lastIndexOf\('\/'\)|title=\{name/)
    expect(view).toContain('const { words, paths } = splitPictures(rest)')
    expect(view).toContain('<Said text={p.text}')  // the copy on its way too
  })
  it('need a few words to go with them: a path alone Claude Code makes an attachment, and the copy would never settle', () => {
    expect(view).toContain("if (withPics && !text.trim()) { toast(t('terminals.chat.picture.addWords')); return }")
    expect(view).toContain("if (withPics && pics.some((x) => !x.path)) { toast(t('terminals.chat.picture.uploading')); return }")
  })
})

describe('a chat whose session is over', () => {
  it('is drawn at rest, on the computer and the phone', () => {
    expect(view).toContain('const screen = useMemo(() => atRest(state.screen, over), [state.screen, over])')
    expect(terminalView).toContain('over={isDead(facts.mark)}')
    expect(view).toContain("t(over ? 'terminals.chat.tool.interrupted' : 'terminals.chat.tool.running')")
    expect(view).toContain('if (!pending.length || over) return')
    expect(view).toContain("${over ? phone ? 'pb-52' : 'pb-24' : 'pb-3'}")  // the last message clear of the card over the end
  })
})

describe('terminal links', () => {
  // 2026-11-18: Claude's long login link, cut into full rows, was not a link (owner's report)
  it('every tab finds links with the finder that joins cut rows, and opens the whole address', () => {
    expect(tab).toContain('linksAt(row, term.cols, line - 1)')
    expect(tab).toContain('clickLink(f.url)')
    expect(tab).not.toContain('WebLinksAddon')
  })
})

// 2026-11-20 report (Linux): "when claude is not starting it should say wait or claude loading", and switching
// modes was slow with nothing showing it was on its way
describe('while Claude starts, and while a mode switch is on its way', () => {
  it('says Claude is starting', () => {
    expect(view).toContain('const wait = starting(screen)')
    expect(view).toMatch(/\{!state\.waiting && wait && \(/)
    expect(view).toContain("t('terminals.chat.view.starting', { who })")  // Claude's or ChatGPT's name
    expect(words.starting).toBe('{who} is starting…')
  })

  it('the mode buttons wait for Claude, and the one clicked pulses until the switch is done', () => {
    expect(view).toContain('disabled={wait || !!switching}')
    expect(view).toMatch(/setSwitching\(m\.value as Mode\)\s+mode\(m\.value as Mode\)\.catch\(fail\)\.finally\(\(\) => setSwitching\(null\)\)/)
    expect(view).toContain("'animate-pulse bg-hover'")
  })
})

describe('stopping and editing a message (2026-11-22 report: messages ran together, some never showed)', () => {
  it("a message Claude gave back comes into the message box to edit, with a note that sending replaces it", () => {
    expect(view).toContain("const inBox = screen?.draft ?? ''")
    expect(view).toContain("const given = echo ? '' : inBox")  // not the message just sent, on its way in
    expect(view).toMatch(/setDraft\(\(d\) => d\.trim\(\) \? d : given\)/)  // never over what you are writing
    expect(view).toContain("t('terminals.chat.view.gaveBack', { who })")
    expect(words.gaveBack).toContain('{who} gave your message back, unsent.')
    expect(view).toContain('onClick={() => { editing.current = given; setDraft(given) }}')
    expect(view).toContain('takesPlaceOf(given, editing.current, msg, back)')
  })
  // 2026-11-30 report: /auto-mode-setup was open, the chat said only "still starting or has a menu open"
  it("a menu only the terminal can work is named, with the terminal and a safe Esc", () => {
    expect(view).toContain(': ask.menu ? (')
    expect(view).toContain('onClick={() => closeMenu().catch(fail)}')
    expect(view).toContain("t('terminals.chat.view.closeMenu')")
    expect(words.closeMenu).toBe('Close it (Esc)')
  })
  // 2026-11-30 report: a "۵" typed in the terminal (Persian keyboard) showed as "Claude gave your message back"
  it("text typed into the box some other way is called that, and can be cleared without sending", () => {
    expect(view).toContain(": gaveBack(state.events, given)")
    expect(view).toContain("tx('terminals.chat.view.unsent', { who,")
    expect(words.unsent).toContain("{who}'s box has text that wasn't sent")
    expect(view).toMatch(/clear\(\)\.then\(/)
  })
  it('every message shows; one stopped and sent again is marked, never left out', () => {
    expect(view).toContain('items(state.events, state.cwd, given, state.links)')
    expect(view).toContain("t('terminals.chat.view.stoppedBefore', { who })")
    expect(words.stoppedBefore).toBe('Stopped before {who} answered · sent again below')
  })
  it('Stop goes through chat.stop (Esc only while Claude works), and a message not sent comes back to the box', () => {
    expect(view).toContain('stop().catch(fail)')
    expect(view).not.toContain("key('escape')")
    expect(view).toContain('setDraft((d) => mine ? backInto(d, text.trim())')  // your words back, and your pictures
    expect(view).toContain('if (withPics) setPics((ps) => [...kept, ...ps])')
    expect(view).toContain('void during(send(msg, place).catch(keep))')
  })
})

// 2026-11-24 report: "when I send msg in claude chat, it doesn't look real, I don't see any animation, or scrolling,
// I should scroll myself"
describe('the chat feels live', () => {
  it('your message shows at once, dimmed, until Claude\'s file has it (not a / command)', () => {
    expect(view).toContain("const p = pends(msg) ? pend(msg, shownItems, pending, Date.now(), `pending-${newId()}`, state) : null")
    expect(view).toContain('settle(pending, shownItems, given, state)')
    expect(view).toContain('{left.map((p) => (')
    expect(view).toContain('opacity-60')
    expect(view).toContain('pendingNote(p, !!screen?.busy, now, who, done)')
    expect(view).toContain("(p.fate === 'notSent' || p.fate === 'unsure') && <CopyButton text={p.text} beside />")
    expect(view).toContain(": beside ? 'flex h-6 shrink-0")  // seen without pointing at it
  })

  it('follows the end whenever the chat grows, not only on a new item, and sending always goes there', () => {
    expect(view).toContain('new ResizeObserver(() => { if (atEnd.current) toEnd(live.current) })')
    expect(view).toContain('grew.observe(body)')
    expect(view).toMatch(/<div ref=\{content\}/)
    expect(view).not.toContain('}, [shownItems.length, ask])')  // the old follow, on the count only
    expect(view).toMatch(/sent\.current = \{ text: msg, at: Date\.now\(\), seen: false \}\s+follow\(\)/)
  })

  it('a smooth scroll of ours never stops the following; you scrolling up does', () => {
    expect(view).toContain("el.scrollTo({ top, behavior: gliding.current ? 'smooth' : 'auto' })")
    expect(view).toContain('if (gliding.current && !up) { if (gap < 2) gliding.current = false; return }')
    expect(view).toContain('atEnd.current = gap < 80')
    expect(view).toContain('onWheel={(e) => { if (e.deltaY < 0) gliding.current = false }}')
    expect(view).toContain('onPointerDown={() => { gliding.current = false }}')
    expect(view).toContain('gliding.current = smooth && !calm()')  // less motion asked for: no glide
    expect(view).toContain("matchMedia('(prefers-reduced-motion: reduce)')")
  })

  it('new messages below while you read further up: a button takes you there', () => {
    expect(view).toMatch(/!atEnd\.current\) setBelow\(true\)/)
    expect(words.newMessages).toBe('New messages')
    expect(view).toContain('<button onClick={follow} aria-label={endLabel} title={endLabel}')
  })

  // 2026-12-15, the owner with a screenshot of a round arrow: "it should be like this, no text"
  it('the button back to the end is a round arrow with no words on it; the words are its name and tip', () => {
    expect(view).toContain("<ArrowDown size={phone ? 18 : 16} aria-hidden /></button>")
    expect(view).toContain("rounded-full border border-line-strong")
    expect(view).toContain("${phone ? 'size-10' : 'size-8'}")
    expect(view).not.toContain("<ArrowDown size={12} />{t(")
  })

  it('what arrives while you watch rises in; the history never does', () => {
    expect(view).toContain('seen.current = arrive(seen.current,')
    expect(view).toContain("state.waiting ? null : landed)")
    expect(view).toContain("rises(seen.current!, id) && !swapped.current.has(id) ? ' chat-in' : ''")
    expect(view).toContain("<Row it={it} rise={still ? '' : rise(it.id)} />")
    expect(view).toContain('<ToolCard t={it} rise={rise} />')
    expect(view).toContain('<Prose text={it.text} rise={rise} />')
    expect(view).toContain('${rise(askId)}')
    expect(view).toContain('<span className="typing" aria-hidden="true"><span /><span /><span /></span>{t(\'terminals.chat.view.working\', { who })}')
    expect(words.working).toBe('{who} is working')
  })
})

// A long chat (2,000 items) took 110 ms to draw again on every read (1.5 s) and on every key typed in the box: every
// reply was read into blocks again and every row drawn again. Now only what changed is drawn.
describe('a long chat stays quick', () => {
  it('each row is drawn again only when its item changed or it starts to rise', () => {
    expect(view).toContain('const Row = memo(function Row(')
    expect(view).toContain('}, (a, b) => a.rise === b.rise && sameItem(a.it, b.it))')
    expect(view).toContain('<Rows ref={rows} items={shownItems}')  // only those near the screen (longChat.test.tsx)
  })
  it('a reply is drawn again only when it changed', () => {
    expect(view).toContain('const Prose = memo(function Prose(')
    expect(page).toContain('export const MarkdownView = memo(MarkdownViewInner)')
  })
  it('the items are worked out again only when a read changed them, not for each key typed', () => {
    expect(view).toMatch(/const shownItems = useMemo\(\(\) => items\(state\.events, state\.cwd, given, state\.links\),\s+\[state\.events, state\.cwd, given, state\.links\]\)/)
  })
  it("opening a path is the same function from draw to draw (a new one draws every link in the chat again)", () => {
    expect(view).toContain('<Open.Provider value={open}>')
    // setViewing is React's own setter: the same from draw to draw too
    expect(view).toMatch(/const open = useCallback\(\(s: Spot\) => \{[\s\S]+?\}, \[(setViewing)?\]\)/)
  })
})

// 2026-12-01 owner: "can you add chats to the Android app, and make it mobile friendly", then "I don't want to have a
// terminal on the phone, the terminal is very hard to use"
describe('on the phone', () => {
  it('nothing leads into a terminal: a menu of the agent is closed with Esc, a command that opens one is held back', () => {
    expect(view).toContain('{ask.menu && phone ? (')
    expect(view).toContain(') : !phone && <button onClick={onTerminal}')
    expect(view).toMatch(/if \(phone && needsTerminal\(msg, agent\.commands\)\) \{[\s\S]+?return\s+\}/)
    expect(view).toContain('{state.unknown && phone && (')
  })
  it('nothing shows only on hover: Copy is under each reply and on each code block', () => {
    expect(view).toContain('{phone && copy}')
    expect(code).toContain("? 'h-8 px-2.5 active:bg-pressed' : 'hidden px-2 py-0.5 group-hover/code:block hover:text-text'")
  })
  it('Stop sits beside Send, and Enter makes a new line (Send sends)', () => {
    expect(view).toContain("{screen?.busy && <button onClick={() => { sent.current = null; stop().catch(fail) }} aria-label={t('terminals.chat.view.stopWho', { who })}")
    expect(words.stopWho).toBe('Stop {who}')
    expect(view).toContain("if (!phone && e.key === 'Enter'")
  })
  it("Model and Effort open as panels from the bottom that Android's Back closes", () => {
    expect(view).toContain('useBack(() => setOpen(false), open)')
    expect(view).toContain('{open && phone && (')
  })
})

// 2026-12-08 owner: the folder in the chat's top bar should be clickable and open it in Code
describe("the chat's folder opens in Code", () => {
  it('is a button that goes to Code with the folder, on the chat\'s cluster', () => {
    expect(chatTitle).toMatch(/<button type="button" onClick=\{\(\) => go\('code', \{ cluster: tab\.cluster, folder \}\)\}/)
    expect(chatTitle).toContain("title={t('code.markdown.openInCode', { path: folder })}")
  })
})

describe('jumping up and down between prompts in the chat', () => {
  it('marks user prompts in the conversation and offers Previous/Next prompt controls on desktop and phone', () => {
    expect(view).toContain('data-prompt={it.id}')
    expect(view).toContain('data-prompt={p.id}')
    expect(view).toContain("promptButton(ArrowUp, t('terminals.history.previousPrompt'), -1)")
    expect(view).toContain("promptButton(ArrowDown, t('terminals.history.nextPrompt'), 1)")
    expect(view).toContain('<button type="button" aria-label={label} title={label} onClick={() => jumpPrompt(dir)}')
    expect(view).toContain("<div role=\"group\" aria-label={t('terminals.history.prompts')}")
  })

  it('keeps the Prompts group as tall as the header buttons beside it (h-8, h-9 on the phone), not taller', () => {
    const nav = view.slice(view.indexOf('const promptNav = ('), view.indexOf('const small = phone ?'))
    expect(nav).toContain("${phone ? 'h-9' : 'h-8'}")
    expect(nav).not.toMatch(/border-line-strong p-0\.5/)  // padding all round made it 2px taller than Limits
  })

  it('fetches earlier messages when stepping up past the first loaded prompt, and clears jump memory on manual scroll', () => {
    expect(view).toContain('if (dir < 0 && state.start > 0)')
    expect(view).toContain('earlierPrompt(spots, want.beforeId)')
    expect(view).toContain('onPointerDownCapture={clearPromptJump}')
    expect(view).toContain('onTouchStart={clearPromptJump}')
  })
})

describe('terminal limit warnings show in the chat view', () => {
  it('renders screen warnings above the message box and warning notes in the conversation', () => {
    expect(view).toContain('{screen?.warning && screen.warning !== dismissedWarn && (')
    expect(view).toContain("if (it.kind === 'note' && it.warn) {")
  })
})

describe('an expired sign-in shows above the message box', () => {
  it('asks for the agent and its marked reply, and its button sends /login, not on the phone', () => {
    expect(view).toContain('needsLoginPrompt(agent.id, shownItems)')
    expect(view).toMatch(/\{!phone && \(\s*<button type="button" onClick=\{\(\) => submit\('\/login'\)\}/)
    expect(words.loginExpired).toContain('/login')
  })
})
