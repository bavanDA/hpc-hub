// The Chat view of a Claude or ChatGPT tab: the conversation, the tool cards, what the agent asks, and a box to write
// to it. The terminal stays underneath, untouched; this only reads the agent's file and types into its session.
// What differs between agents (its name, its / commands, Claude's model and mode switches) is in agents.ts.
// phone: the Android app's layout (mobile/src/parts/terminal/TerminalPane.tsx): full width, big taps, nothing that
// shows only on hover, the Model and Effort lists as panels from the bottom, Stop beside Send. The phone has no
// terminal (2026-12-01 owner: "the terminal is very hard to use"), so nothing there leads into one: a menu of the
// agent's own is closed with Esc, and a / command that opens one is left for the computer.
import { ArrowDown, ArrowUp, Brain, Check, ChevronDown, Copy, Ellipsis, FileText, Gauge, ImagePlus, ListTodo, Loader2, Pencil, Search, Square, SquareTerminal, TriangleAlert, Wrench, X } from 'lucide-react'
import { createContext, memo, useCallback, useContext, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type ClipboardEvent as PasteEvent, type KeyboardEvent as KeyPress, type ReactNode, type DragEvent } from 'react'

import { t, tn, tx } from '../../i18n'
import { useGo } from '../../nav'
import { copyText, readClipboard, readImage } from '../app/clipboard'
import { ContextMenu, type MenuItem } from '../files/ContextMenu'
import { parent } from '../files/format'
import { chatMenu } from './chatMenu'
import { openLimits } from './limits'
import { useClusters } from '../clusters/store'
import { hasSeveralClusters } from '../multirun/picks'
import { RunClustersDialog } from '../multirun/RunClustersDialog'
import { useSeveral } from '../multirun/switch'
import { inTauri } from '../app/platform'
import { noted } from '../report/recent'
import { chromeProfilesListed, getProfiles, openLink, pickProfile } from '../app/openLink'
import { ltrRuns, RIGHT, turns } from '../markdown/ltr'
import { MarkdownView } from '../markdown/MarkdownView'
import { splitHits } from '../reader/hits'
import { TextFind } from '../reader/TextFind'
import { useEvent } from '../../hooks'
import { useToast } from '../useToast'
import { call, type CallError } from '../../rpc'
import { codexSlug, effortChoices, effortLine, effortValue, modelChoices, modelLine, type CodexModel } from './codexModels'
import { AGY_FALLBACK, agentEffortChoices, agentModelChoices, agentModelCommand, CURSOR_FALLBACK, type AgentModel } from './agentModels'
import { pictureUrl, imageIn, toBase64 } from '../terminals/imageData'
import type { Tab } from '../terminals/tabs'
import { chatAgentOf, CHAT_AGENTS } from './agents'
import { change, during, held, landed as pasted, newId, useHeld, type Held } from './held'
import { pickedNow } from './model'
import { arrive, history, rises, type Arrivals } from './arrivals'
import { DRAFTS_CLEARED, isEcho } from './draft'
import { agentOver } from './ending'
import { looked } from './looked'
import { mayHold, placeIn, spotAt, useHits, type Spot as HitSpot } from './findHits'
import { earlierPrompt, nextPrompt, stillThere, PROMPT_PAD, promptSpots, type PromptSpot } from './promptJump'
import { atRest, EFFORTS, gaveBack, hookBlocked, isHookNote, items, MODES, OTHER_MODES, modelFamily, modelsNow, needsTerminal, opensUsage, sameItem, starting, takesPlaceOf, toolHolds, type Item, type Mode } from './model'
import { goesToSignIn, needsLoginPrompt } from './signIn'
import { backInto, pend, PENDING_MS, pendingNote, pends, settle, without, type Pending } from './pending'
import { previewable } from './fileKind'
import { openSpot } from './openSpot'
import { mayHoldPicture, picturesIn, splitPictures, withPictures } from './pasteImage'
import { copiedFiles, filesIn, maybeCopied, nameOf, splitFiles, typeInto, withFiles } from './pasteFile'
import { AgentsAtWork } from './AgentsAtWork'
import { AskAnswers, AskDetail } from './AskAnswers'
import { FileChip } from './FileChip'
import { FileView } from './FileView'
import { Pictures, rememberPicture, Thumb } from './pictures'
import { resolve, type Spot } from './paths'
import { Printed } from './Printed'
import { offersRestart } from './restart'
import { RestartButton, useRestart } from './RestartButton'
import { Rows, type RowsHandle } from './Rows'
import { UsagePopover } from './UsagePopover'
import { lookBegan, useChat } from './useChat'
import { useDictionary } from './dictionarySetting'
import { WordCard, type WordPick } from './WordCard'
import { wordUnder } from './words'

type Tool = Extract<Item, { kind: 'tool' }>

/** Less motion asked for: scrollTo's own smooth ignores the CSS that turns smooth scrolling off. */
const calm = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches

// Ctrl+F: what you look for, marked wherever the chat draws text (never by changing the page afterwards)
const Find = createContext('')
// a path in a reply, clicked: opens in Code on the chat's cluster, from the chat's folder
const Open = createContext<(s: Spot) => void>(() => {})
// the agent's name, for what the chat says ("Copy ChatGPT's reply")
const Who = createContext('Claude')
// on a phone: the phone's layout, and Android's Back for what opens over the chat
const Phone = createContext(false)
// a file you pasted, clicked: shown over the chat
const View = createContext<(path: string) => void>(() => {})
const Folder = createContext('')  // the folder the agent works in: a picture it names in a reply is there
const Where = createContext('')  // the tab's cluster: your pictures come from there
const Opened = createContext(new Map<string, boolean>())  // cards you opened or closed: kept while they are out of the page (Rows.tsx)
const Over = createContext(false)  // the session is over: a command with no result was cut off, not running
/** Android's Back closes what is open (the phone's useBackLayer). */
export type UseBack = (onBack: () => void, active: boolean) => void
const noBack: UseBack = () => {}
const BAR_WORDS = 1160  // the top bar's width that has room for all its words in one row
const BAR_TITLE = 720  // and for the Prompts arrows beside them (they are in the menu at its end then)
const BAR_TINY = 560  // under this, Chat and Terminal are icons too
const Back = createContext<UseBack>(noBack)

/** Text with what you look for marked. */
function Hl({ text }: { text: string }) {
  const q = useContext(Find)
  if (!q) return <>{text}</>
  return <>{splitHits(text, q).map((part, k) => k % 2
    ? <mark key={k} className="chat-hit rounded-[2px] bg-[rgb(229_165_10/0.4)] text-inherit data-[on]:bg-[rgb(230_97_0/0.6)]">{part}</mark>
    : part)}</>
}

/** Hl for words that may be Persian or Arabic: each line reads by its own words, and commands, paths and dates in it
 *  from the left (ltr.ts). A text that holds what you look for stays whole, for its marks. */
function Words({ text, className }: { text: string; className: string }) {
  const q = useContext(Find)
  const parts: ReactNode[] = []
  if (RIGHT.test(text) && !mayHold(text, q)) {
    let at = 0
    for (const [a, b] of ltrRuns(text)) {
      if (!turns(text.slice(a, b))) continue
      parts.push(text.slice(at, a), <bdi key={a} dir="ltr">{text.slice(a, b)}</bdi>)
      at = b
    }
    parts.push(text.slice(at))
  }
  return <div dir="auto" className={`[unicode-bidi:plaintext] ${className}`}>{parts.length ? parts : <Hl text={text} />}</div>
}

/** A small Copy button, shown when you point at what it copies (on a phone, always there, under the reply). beside: always
 * there, in a row with other things. */
function CopyButton({ text, label = t('common.copy'), beside = false }: { text: string; label?: string; beside?: boolean }) {
  const toast = useToast()
  const phone = useContext(Phone)
  return (
    <button aria-label={label} title={label} onClick={() => copyText(text).then(() => toast(t('common.copied'))).catch((e: Error) => toast(e.message))}
      className={phone ? `${beside ? 'shrink-0' : '-ml-2 self-start'} flex h-9 items-center gap-1.5 rounded-md px-2 text-sm text-dim active:bg-pressed`
        : beside ? 'flex h-6 shrink-0 items-center gap-1 rounded-md px-1.5 hover:bg-hover hover:text-text'
        : `absolute top-1.5 right-1.5 hidden items-center gap-1 rounded-md border border-line-strong bg-window px-2 py-0.5
        text-xs text-dim group-hover:flex hover:text-text`}>
      <Copy size={phone ? 14 : 12} />{t('common.copy')}</button>
  )
}

// memo: the chat is drawn again with every read (1.5 s) and every key typed in the box; a reply that didn't change
// isn't read again. It is drawn as the Code page draws a Markdown file (tables, math, code in the editor's colors):
// paths in it open in Code, links in the browser, what you look for is marked.
const Prose = memo(function Prose({ text, rise }: { text: string; rise: string }) {
  const who = useContext(Who)
  const phone = useContext(Phone)
  const q = useContext(Find)
  const open = useContext(Open)
  const cluster = useContext(Where), dir = useContext(Folder)
  const source = useMemo(() => cluster && dir ? { cluster, dir } : undefined, [cluster, dir])
  const copy = <CopyButton text={text} label={t('terminals.chat.view.copyReply', { who })} />
  return (
    <div className={`group relative flex flex-col ${phone ? '' : 'pr-16 '}${rise}`}>
      {!phone && copy}
      <MarkdownView text={text} look="chat" source={source} find={mayHold(text, q) ? q : ''} phone={phone} onSpot={open} />
      {phone && copy}
    </div>
  )
})

const ICON: Record<string, typeof FileText> = { Read: FileText, Edit: Pencil, MultiEdit: Pencil, Write: Pencil,
  Patch: Pencil, Bash: SquareTerminal, Grep: Search, Glob: Search, TodoWrite: ListTodo, Thinking: Brain }

function ToolCard({ t: tool, rise }: { t: Tool; rise: string }) {
  const opened = useContext(Opened)
  const [open, setOpenNow] = useState(() => opened.get(tool.id) ?? !!tool.plan)  // a plan is there to be read
  const setOpen = (on: boolean) => { opened.set(tool.id, on); setOpenNow(on) }
  const q = useContext(Find)
  const phone = useContext(Phone)
  const over = useContext(Over)
  const openPath = useContext(Open)
  const Icon = ICON[tool.name] ?? Wrench
  if (tool.todos) {
    return (
      <div className={`rounded-xl border border-line bg-card px-4 py-3 text-sm${rise}`}>
        <div className="mb-1 text-xs font-semibold text-dim">{t('terminals.chat.tool.toDo')}</div>
        {tool.todos.map((todo, i) => (
          <div key={i} className={`flex items-center gap-2 py-0.5 ${todo.status === 'completed' ? 'text-dim line-through' : ''}`}>
            {todo.status === 'completed' ? <Check size={14} className="text-ok" />
              : <span className={`size-3 rounded-full border-2 ${todo.status === 'in_progress' ? 'border-accent' : 'border-line-strong'}`} />}
            {todo.text}
          </div>
        ))}
      </div>
    )
  }
  const body = tool.diff || !!tool.result?.trim() || tool.detail || tool.code || tool.plan  // an empty result (Cursor keeps none) opens to nothing
  const shown = open || (!!q && toolHolds(tool, q))
  const running = tool.result === null && !tool.error && !over
  const thinking = tool.name === 'Thinking'
  return (
    <div className={`overflow-hidden rounded-xl border transition-colors ${tool.error ? 'border-bad/50 bg-card'
      : running ? 'tool-running border-line-strong bg-card shadow-[0_1px_2px_rgb(0_0_0/0.04)]'
      : thinking ? 'border-line bg-inset/45' : 'border-line bg-card'}${rise}`}>
      <button onClick={() => setOpen(!shown)} aria-expanded={shown} disabled={!body}
        className={`flex w-full items-center gap-2.5 px-3 py-2.5 text-left text-sm transition-colors hover:bg-hover disabled:hover:bg-transparent${
          phone ? ' min-h-11 active:bg-pressed' : ''}`}>
        <Icon size={15} className={`shrink-0 ${running ? 'animate-pulse text-text' : 'text-dim'}`} />
        <b className="shrink-0 font-semibold">{tool.verb}</b>
        <span className="min-w-0 truncate font-mono text-[12.5px] text-dim"><Hl text={tool.target} /></span>
        {tool.code?.includes('\n') && <span className="shrink-0 text-xs text-dim">{tn('terminals.chat.tool.lines', tool.code.split('\n').length)}</span>}
        <span className="flex-1" />
        {tool.error && <span className="text-xs font-medium text-bad">{t('terminals.chat.tool.failed')}</span>}
        {tool.result === null && !tool.error && (
          <span className="flex shrink-0 items-center gap-1.5 text-xs text-dim">
            {running && <Loader2 size={12} className="animate-spin text-text" aria-hidden />}
            <span className={running ? 'chat-shimmer' : ''}>{t(over ? 'terminals.chat.tool.interrupted' : 'terminals.chat.tool.running')}</span>
          </span>
        )}
        {tool.result !== null && !tool.error && !thinking && <Check size={13} className="shrink-0 text-ok-dot" aria-hidden />}
        {body && <ChevronDown size={14} className={`shrink-0 text-dim transition-transform ${shown ? 'rotate-180' : ''}`} />}
      </button>
      {shown && (
        <div className="border-t border-line">
          {tool.code && (
            <div className="group relative border-b border-line/60">
              <pre data-command className="m-0 max-h-80 overflow-auto px-4 py-2 font-mono text-[12.5px] leading-5 whitespace-pre-wrap [overflow-wrap:anywhere]"><Hl text={tool.code} /></pre>
              <CopyButton text={tool.code} />
            </div>
          )}
          {tool.detail && <Words text={tool.detail} className="px-4 py-2 text-sm whitespace-pre-wrap text-dim [overflow-wrap:anywhere]" />}
          {tool.plan && (
            <div className="group relative px-4 py-3">
              <MarkdownView text={tool.plan} look="chat" find={mayHold(tool.plan, q) ? q : ''} phone={phone} onSpot={openPath} />
              <CopyButton text={tool.plan} />
            </div>
          )}
          {tool.diff && (
            <div className="overflow-x-auto font-mono text-[12.5px] leading-5">
              {tool.diff.map((d, i) => (
                <div key={i} className={`px-4 whitespace-pre ${d.kind === 'del' ? 'bg-bad-bg text-bad'
                  : d.kind === 'add' ? 'bg-ok-bg text-ok' : 'text-dim'}`}>
                  {d.kind === 'del' ? '− ' : d.kind === 'add' ? '+ ' : '  '}<Hl text={d.text} /></div>
              ))}
            </div>
          )}
          {tool.result !== null && tool.result.trim() && (
            <pre className="m-0 max-h-80 overflow-auto px-4 py-2 font-mono text-[12.5px] leading-5 text-dim"><Hl text={tool.result} /></pre>
          )}
        </div>
      )}
    </div>
  )
}

/** A message of yours: the pictures and files you pasted (pictures.tsx, FileChip.tsx), then your words, without
 *  their paths. */
function Said({ text, className }: { text: string; className: string }) {
  const cluster = useContext(Where)
  const view = useContext(View)
  const { rest, files } = splitFiles(text)
  const { words, paths } = splitPictures(rest)
  return <>
    <Pictures cluster={cluster} paths={paths} />
    {files.length > 0 && <div className={`flex max-w-full flex-wrap justify-end gap-1.5${paths.length ? ' mt-1.5' : ''}`}>
      {files.map((path, i) => <FileChip key={`${i}-${path}`} name={nameOf(path)} onOpen={() => view(path)} />)}</div>}
    {words && <Words text={words} className={`${className}${paths.length || files.length ? ' mt-1.5' : ''}`} />}
  </>
}

/** One item of the chat. memo: drawn again only when it changed (sameItem) or starts to rise, not for every read
 * of the chat or key typed in the box (2,000 items took 110 ms each time). */
const Row = memo(function Row({ it, rise }: { it: Item; rise: string }) {
  const who = useContext(Who)
  const most = useContext(Phone) ? 'max-w-[88%]' : 'max-w-[78%]'  // how wide your messages may get
  if (it.kind === 'tool') return <ToolCard t={it} rise={rise} />
  if (it.kind === 'user' && it.again) {  // stopped before an answer, sent again below: kept, quietly
    return (
      <div data-prompt={it.id} className={`flex ${most} flex-col items-end gap-1 rounded-2xl self-end${rise}`}>
        <Said text={it.text} className="rounded-2xl border border-dashed border-line-strong px-4 py-2.5 whitespace-pre-wrap text-dim" />
        <span className="text-xs text-dim">{t('terminals.chat.view.stoppedBefore', { who })}</span>
      </div>
    )
  }
  if (it.kind === 'user') {
    return <div data-prompt={it.id} className={`flex ${most} flex-col items-end rounded-2xl self-end${rise}`}>
      <Said text={it.text} className="rounded-2xl rounded-br-md border border-line/70 bg-control px-4 py-2.5 whitespace-pre-wrap shadow-[0_1px_2px_rgb(0_0_0/0.04)] [overflow-wrap:anywhere]" /></div>
  }
  if (it.kind === 'command') {
    return <div className={`self-end font-mono text-sm text-dim${rise}`}><Hl text={it.text} /></div>
  }
  if (it.kind === 'note' && isHookNote(it)) {
    return <div role="alert" className={`rounded-xl border border-line-strong bg-warn-bg px-4 py-3 text-sm whitespace-pre-wrap${rise}`}>
      <b>{it.text.split('\n')[0]}</b>{it.text.includes('\n') && <>{'\n'}<Hl text={it.text.slice(it.text.indexOf('\n') + 1)} /></>}</div>
  }
  if (it.kind === 'note' && it.warn) {
    return <div role="status" className={`flex items-start gap-2 rounded-xl border border-warn/50 bg-warn-bg px-3.5 py-2.5 text-sm whitespace-pre-wrap${rise}`}>
      <TriangleAlert size={15} className="mt-0.5 shrink-0 text-warn" aria-hidden /><span><Hl text={it.text} /></span></div>
  }
  if (it.kind === 'note' && it.text.includes('\n')) return <Printed text={it.text} className={rise}><Hl text={it.text} /></Printed>
  if (it.kind === 'note') return <div className={`text-center text-xs whitespace-pre-wrap text-dim${rise}`}><Hl text={it.text} /></div>
  return <Prose text={it.text} rise={rise} />
}, (a, b) => a.rise === b.rise && sameItem(a.it, b.it))

function Menu<T extends string>({ label, value, choices, onPick, note, brief = label, busy = false, right = false }: { label: string; value: string
  choices: { value: T; label: string; note: string }[]; onPick: (v: T) => void; note: string
  brief?: string; busy?: boolean; right?: boolean }) {
  const [open, setOpen] = useState(false)
  const phone = useContext(Phone)
  const useBack = useContext(Back)
  useBack(() => setOpen(false), open)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc)
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc) }
  }, [open])
  const shown = choices.find((c) => c.value === value)?.label ?? t('terminals.chat.view.default')
  const known = choices.some((c) => c.value === value)
  return (
    <div ref={box} className="relative shrink-0">
      <button onClick={() => setOpen(!open)} aria-expanded={open} title={open ? undefined : label} disabled={busy}
        className={`flex items-center gap-1.5 rounded-lg disabled:opacity-60 border border-line-strong px-2.5 text-sm hover:bg-hover ${
          phone ? 'h-9 whitespace-nowrap active:bg-pressed' : 'h-8'}`}>
        {phone && !known ? <span>{label}</span>
          : <>{!phone && <span className="text-dim group-data-narrow/bar:sr-only">{label}</span>}{known ? <b className="font-semibold">{shown}</b>
            : <><b className="font-semibold group-data-narrow/bar:hidden">{shown}</b><span aria-hidden className="hidden group-data-narrow/bar:inline">{brief}</span></>}</>}
        <ChevronDown size={12} className="group-data-tiny/bar:hidden" />
      </button>
      {open && phone && (  // a panel from the bottom: a list under the button would be cut by the row that scrolls
        <div className="fixed inset-0 z-50 flex flex-col justify-end bg-scrim" style={{ bottom: 'var(--kb, 0px)' }}
          onClick={() => setOpen(false)}>
          <div role="menu" aria-label={label} onClick={(e) => e.stopPropagation()}
            className="on-top chat-in max-h-[85%] overflow-y-auto rounded-t-2xl bg-raised px-2 pt-2 pb-[calc(var(--bottom,0px)+12px)]
              shadow-[var(--shadow-dialog)]">
            <div className="mx-auto mb-1 h-1 w-9 rounded-full bg-line-strong" />
            <div className="px-3 pt-2 pb-1 font-semibold">{label}</div>
            {choices.map((c) => (
              <button key={c.value} role="menuitem" onClick={() => { setOpen(false); onPick(c.value) }}
                className={`flex min-h-14 w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left
                  active:bg-pressed ${c.value === value ? 'bg-hover' : ''}`}>
                <span><b className="block font-semibold">{c.label}</b><span className="text-sm text-dim">{c.note}</span></span>
                {c.value === value && <Check size={18} className="shrink-0 text-accent" />}
              </button>
            ))}
            <div className="mt-1 border-t border-line px-3 pt-2.5 pb-1 text-sm text-dim">{note}</div>
          </div>
        </div>
      )}
      {open && !phone && (
        <div role="menu" aria-label={label}
          className={`menu-in absolute top-9 ${right ? 'right-0' : 'left-0'} z-30 w-64 rounded-xl bg-raised p-1.5 shadow-[var(--shadow-menu)]`}>
          {choices.map((c) => (
            <button key={c.value} role="menuitem" onClick={() => { setOpen(false); onPick(c.value) }}
              className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm hover:bg-hover
                ${c.value === value ? 'bg-hover' : ''}`}>
              <span><b className="block font-semibold">{c.label}</b><span className="text-xs text-dim">{c.note}</span></span>
              {c.value === value && <Check size={14} className="text-accent" />}
            </button>
          ))}
          <div className="mt-1 border-t border-line px-2.5 pt-2 pb-1 text-xs text-dim">{note}</div>
        </div>
      )}
    </div>
  )
}

/** A key of the input method's (Chinese, Japanese): WebKit says so only by 229 on the one that ends the composing. */
const composing = (e: KeyPress) => e.nativeEvent.isComposing || e.keyCode === 229

/** phone: the Android app's layout; useBack: Android's Back closes the Model and Effort panels there; over: the
 * session is not running any more (it ended, or went with its node), so nothing here is still on its way. */
type ChatProps = { tab: Tab; shown: boolean; title: ReactNode; toggle: ReactNode; onTerminal: () => void
  phone?: boolean; useBack?: UseBack; over?: boolean
  terminal?: boolean; barShown?: boolean; slot?: (el: HTMLElement | null) => void }  // over the terminal: only the top bar, with room for the terminal's jumps

/** A tab's chat, drawn from the first time it shows. Every open chat was drawn whole, behind the one you see, so
 * nine long ones took 16 s to come back to (2026-12-22). */
export function ChatView(props: ChatProps) {
  const [drawn, setDrawn] = useState(props.shown)
  const now = props.shown || (!!props.terminal && !!props.barShown)
  if (now && !drawn) setDrawn(true)
  return drawn || now ? <Chat {...props} /> : null
}

function Chat({ tab, shown, title, toggle, onTerminal, phone = false, useBack = noBack, over = false, terminal = false, barShown = shown, slot }: ChatProps) {
  const toast = useToast()
  const input = useRef<HTMLTextAreaElement>(null)
  const go = useGo()
  const { state, landed, own, send, key, answer, clear, closeMenu, stop, background, mode, earlier, readingBack } = useChat(tab, barShown, terminal)
  const agent = chatAgentOf(tab.session) ?? CHAT_AGENTS[0]
  const who = agent.name
  const [switching, setSwitching] = useState<Mode | null>(null)  // a mode switch on its way (a few presses)
  const [dismissedWarn, setDismissedWarn] = useState('')  // dismissed screen warning text (a newer warning shows again)
  const [dismissedLogin, setDismissedLogin] = useState('')  // dismissed expired-login banner id
  // what you typed, what goes with it, and what waits its turn: kept beside the view, for every window (held.ts)
  const { text: draft, pics, files, pending, sent } = useHeld(tab)
  const setDraft = (to: string | ((was: string) => string)) => change(tab, 'text', to)
  const setPics = (to: Held['pics'] | ((was: Held['pics']) => Held['pics'])) => change(tab, 'pics', to)
  const setFiles = (to: Held['files'] | ((was: Held['files']) => Held['files'])) => change(tab, 'files', to)
  const setPending = (to: Held['pending'] | ((was: Held['pending']) => Held['pending'])) => change(tab, 'pending', to)
  const [slash, setSlash] = useState(false)
  const [menuAt, setMenuAt] = useState<{ x: number; y: number; items: MenuItem[][] } | null>(null)
  const [model, setModel] = useState('')  // what you just picked, until Claude's next answer says what it used
  const [effort, setEffort] = useState('')
  const used = state.using  // read from Claude's latest answer (chat_view.using): the menus show what it really uses
  useEffect(() => { setModel(''); setEffort('') }, [used.model, used.effort])
  const list = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const area = useRef<HTMLDivElement>(null)
  const dictionary = useDictionary()  // Settings, Dictionary: a double-click on a plain word shows what it means
  // the right-click menu's "Open in another Chrome profile" needs to know at once whether the switch is on
  useEffect(() => { if (!phone) void getProfiles() }, [phone])
  const [word, setWord] = useState<WordPick | null>(null)
  const atEnd = useRef(true)  // following the end: what comes in scrolls into view
  const gliding = useRef(false)  // a smooth scroll of ours to the end, on its way: it never ends following
  const lastTop = useRef(0)
  const [below, setBelow] = useState(false)  // something new came below while you read further up
  const [away, setAway] = useState(false)  // you read further up: a button takes you back to the end
  const rows = useRef<RowsHandle>(null)  // the chat's rows: those near the screen are in the page (Rows.tsx)
  const [opened] = useState(() => new Map<string, boolean>())
  const [finding, setFinding] = useState(false)
  const [query, setQuery] = useState('')
  const [hit, setHit] = useState<{ query: string; at: HitSpot | null }>({ query: '', at: null })  // the match you are on
  const findBox = useRef<HTMLInputElement>(null)
  const q = useDeferredValue(finding ? query.trim() : '')  // the letter first, then the marks
  const openFind = () => { setFinding(true); requestAnimationFrame(() => { findBox.current?.focus(); findBox.current?.select() }) }
  const closeFind = () => { setFinding(false); setQuery('') }
  const screen = useMemo(() => atRest(state.screen, over), [state.screen, over])
  // what sits unsent in Claude's input box: a message it gave back when you stopped it before it answered, or the
  // one you went back to. It comes into the box below to edit; sending replaces it (2026-11-22 report)
  // Not the message you just sent, on its way in (2026-11-24 report: it came back into the box once sent)
  const inBox = screen?.draft ?? ''
  const echo = isEcho(inBox, sent.current)
  const given = echo ? '' : inBox
  // worked out again only when a read brought something (not for each key typed in the box)
  const shownItems = useMemo(() => items(state.events, state.cwd, given, state.links),
    [state.events, state.cwd, given, state.links])
  const picked = useMemo(() => pickedNow(shownItems), [shownItems])  // what it says it switched to since its last answer
  const took = useRef('')
  const editing = useRef('')  // the text of the agent's box that came into yours to edit
  // read since the view opened: what it held from before may be old by now (the tab was in a window of its own)
  const read = landed > 0 || (!!tab.ended && !!state.file)
  // while the terminal shows, its box is yours to type in there: nothing of it comes here. Back in Chat, only what a
  // look since then finds in it (an older one may hold half of what you typed and sent there)
  const fresh = !terminal && (own || !!tab.ended)
  useEffect(() => {
    if (!read || !fresh) return
    if (echo) { sent.current!.seen = true; return }
    if (!given) {
      took.current = editing.current = ''
      if (sent.current?.seen) sent.current = null  // Enter took it: what shows there from now on is Claude's
      return
    }
    if (given === took.current) return
    took.current = given
    if (!draft.trim()) editing.current = given
    setDraft((d) => d.trim() ? d : given)
  }, [given, echo, read, fresh])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // Settings > Clear chat previews and drafts: the open box empties too
    const cleared = () => setDraft('')
    window.addEventListener(DRAFTS_CLEARED, cleared)
    return () => window.removeEventListener(DRAFTS_CLEARED, cleared)
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  const wait = starting(screen)  // Claude is still starting: say so, and nothing to switch yet
  const ask = screen?.ask ?? null
  const loginId = useMemo(() => (over || ask) ? null : needsLoginPrompt(agent.id, shownItems), [over, ask, agent.id, shownItems])
  // Claude's sign-in is done in the terminal: there by itself, once each time it shows (signIn.ts)
  useEffect(() => {
    if (phone || !shown || !goesToSignIn(tab.key, screen ? !!screen.ask?.signIn : null)) return
    onTerminal()
    toast(t('terminals.chat.view.signInHere', { who }))
  }, [screen, shown]) // eslint-disable-line react-hooks/exhaustive-deps

  // your message at once, dimmed until Claude's file has it (2026-11-24 report: sending looked like nothing happened)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!pending.length || over) return
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(tick)
  }, [pending.length, over])
  const { left, took: inFile } = settle(pending, shownItems, given, state)
  const gone = pending.filter((p) => !left.includes(p)).map((p) => p.id)
  useEffect(() => {
    if (read && gone.length) setPending((ps) => without(ps, shownItems, given, state))
  }, [read, gone.join()])  // eslint-disable-line react-hooks/exhaustive-deps
  // the agent has ended: its file is read a last time, then what it never took is back in your box (ending.ts). Its
  // screen says how things were when that look began
  const done = over || !!screen?.ended
  const lookedAt = over ? Infinity : lookBegan(tab.key)
  useEffect(() => { if (lookedAt) agentOver(tab, done, lookedAt) }, [tab, tab.key, done, lookedAt, pending.length])
  // long after, nothing at work and its file read: nobody knows what became of it
  const lost = read && !done && !screen?.busy && left.some((p) => !p.fate && now - p.at > PENDING_MS)
  useEffect(() => {
    if (lost) setPending((ps) => ps.map((p) => !p.fate && now - p.at > PENDING_MS ? { ...p, fate: 'unsure' } : p))
  }, [lost])  // eslint-disable-line react-hooks/exhaustive-deps
  const swapped = useRef(new Set<string>())  // yours, in Claude's file in a dimmed copy's place: no second rise
  for (const id of inFile) swapped.current.add(id)

  // what arrives while you watch comes in with a short rise; never the history, on opening or coming back
  const seen = useRef<Arrivals | undefined>(undefined)
  const askId = ask ? `ask:${(ask.id ?? ask.question).split('.')[0]}` : ''  // after the dot: what is checked in it so far
  if (seen.current && state.older.length) seen.current = history(seen.current, state.older)  // read back: still
  seen.current = arrive(seen.current, [...shownItems.map((it) => it.id), ...(askId ? [askId] : [])], shown,
    state.waiting ? null : landed)
  useEffect(() => { if (askId) { setModel(''); setEffort('') } }, [askId])  // "Switch model?": not on yet, and you may say no
  const live = useRef(false)
  live.current = !seen.current.quiet
  const rise = (id: string) => rises(seen.current!, id) && !swapped.current.has(id) ? ' chat-in' : ''

  // Ctrl+F (⌘F on a Mac) while the chat shows: find in the conversation
  useEffect(() => {
    if (!shown) return
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'f') { e.preventDefault(); openFind() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [shown])
  // Ctrl+B, as in Claude: the shell command it runs now goes on in the background (only while Claude offers it)
  const canBackground = !!screen?.background
  useEffect(() => {
    if (!shown || !canBackground) return
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        background().catch(fail)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [shown, canBackground])  // eslint-disable-line react-hooks/exhaustive-deps
  // what you look for, counted in the chat's texts (findHits.ts): only the rows near the screen are drawn
  const waitingIds = left.map((p) => p.id).join(' ')
  const searched = useMemo(() => [...shownItems, ...left.map((p) => ({ kind: 'user' as const, id: p.id, text: p.text }))],
    [shownItems, waitingIds])  // eslint-disable-line react-hooks/exhaustive-deps
  const hits = useHits(searched, q, finding)
  const hitAt = hit.query === q ? placeIn(hits, hit.at) : -1
  useEffect(() => {  // a new word: its first match; one that is gone: the first again
    if (hits.query === q && hitAt < 0 && (hits.total || hit.at)) setHit({ query: q, at: spotAt(hits, 0) })
  }, [hits, q, hitAt, hit.at])
  const step = (back: boolean) => {
    if (hits.total) setHit({ query: q, at: spotAt(hits, (Math.max(hitAt, 0) + (back ? hits.total - 1 : 1)) % hits.total) })
  }
  const rowNow = (id: string) => [...(content.current?.querySelectorAll<HTMLElement>('[data-row], [data-prompt]') ?? [])]
    .find((el) => (el.dataset.row ?? el.dataset.prompt) === id)
  /** The match you are on, marked in the page when its row is there (it comes and goes as you scroll). */
  const markHit = () => {
    const at = q && hit.query === q ? hit.at : null
    const marks = at ? rowNow(at.id)?.querySelectorAll<HTMLElement>('mark.chat-hit') : undefined
    const on = at && marks?.length ? marks[Math.min(at.k, marks.length - 1)] : undefined
    list.current?.querySelectorAll<HTMLElement>('mark.chat-hit[data-on]').forEach((m) => { if (m !== on) delete m.dataset.on })
    if (on) on.dataset.on = '1'
    return on
  }
  useEffect(() => {
    if (!q || hit.query !== q || !hit.at) { markHit(); return }
    atEnd.current = false
    gliding.current = false
    const show = () => markHit()?.scrollIntoView({ block: 'center' })
    if (!rows.current?.reveal(hit.at.id, show)) show()  // yours on its way: always in the page
  }, [hit, q])  // eslint-disable-line react-hooks/exhaustive-deps

  /** To the end: smoothly for what arrives while you watch, at once for the history. */
  const toEnd = (smooth: boolean) => {
    const el = list.current
    if (!el) return
    const top = el.scrollHeight - el.clientHeight
    if (top - el.scrollTop < 1) return
    gliding.current = smooth && !calm()
    if (gliding.current && top - el.scrollTop > el.clientHeight) el.scrollTop = top - el.clientHeight  // the last screen of the way
    el.scrollTo({ top, behavior: gliding.current ? 'smooth' : 'auto' })
  }
  // follow the end while you are at it, whatever grows: a new item, a result, the working row, a question, a box
  // that takes room below. It followed only when the number of items changed, so you scrolled yourself
  // (2026-11-24 report: "I don't see any animation, or scrolling, I should scroll myself")
  useLayoutEffect(() => {
    const el = list.current, body = content.current
    if (!el || !body || typeof ResizeObserver === 'undefined') return
    const grew = new ResizeObserver(() => { if (atEnd.current) toEnd(live.current) })
    grew.observe(body)
    grew.observe(el)
    return () => grew.disconnect()
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps
  useLayoutEffect(() => { if (shown && atEnd.current) toEnd(false) }, [shown])  // eslint-disable-line react-hooks/exhaustive-deps
  // something new at the end while you read further up: a button takes you there
  const tip = `${shownItems.at(-1)?.id ?? ''} ${askId}`
  const lastTip = useRef(tip)
  useEffect(() => {
    if (tip !== lastTip.current && lastTip.current.trim() && !atEnd.current) setBelow(true)
    lastTip.current = tip
  }, [tip])
  const endLabel = t(below ? 'terminals.chat.view.newMessages' : 'terminals.chat.view.toEnd')
  const jumpedPrompt = useRef<string | null>(null)  // the prompt you last jumped to: Up and Down step from it
  const jumpedAt = useRef(0)
  const wantEarlier = useRef<{ beforeId: string | null; hops: number } | null>(null)
  useEffect(() => { jumpedPrompt.current = null; wantEarlier.current = null }, [tab.key, state.file])
  useEffect(() => { if (!readingBack && state.error) wantEarlier.current = null }, [readingBack, state.error])
  const clearPromptJump = () => { jumpedPrompt.current = null; wantEarlier.current = null }
  const follow = () => { clearPromptJump(); atEnd.current = true; setBelow(false); setAway(false)
    if (rows.current) rows.current.revealEnd(() => toEnd(true))
    else toEnd(true)
  }
  /** Your messages, those in the chat and those still on their way below it. */
  const prompts = (): PromptSpot[] => [...rows.current?.prompts() ?? [],
    ...promptSpots(list.current!, content.current!).filter((s) => left.some((p) => p.id === s.id))]
  const jumpTo = (id: string) => {
    jumpedPrompt.current = id
    jumpedAt.current = performance.now()
    wantEarlier.current = null
    const there = rowNow(id)
    if (!rows.current?.reveal(id, focusPrompt) && there) focusPrompt(there, true)
  }
  const focusPrompt = (row: HTMLElement, near: boolean) => {
    const el = list.current, target = row.querySelector<HTMLElement>('[data-prompt]') ?? row
    if (!el) return
    const maxTop = Math.max(0, el.scrollHeight - el.clientHeight)
    const top = row.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop
    const targetTop = Math.max(0, Math.min(top - PROMPT_PAD, maxTop))
    atEnd.current = maxTop - targetTop < 80
    if (atEnd.current) { setBelow(false); setAway(false) }
    gliding.current = false
    el.scrollTo({ top: targetTop, behavior: calm() || !near ? 'auto' : 'smooth' })  // far away: at once
    if (!calm() && typeof target.animate === 'function') {
      target.animate([
        { boxShadow: '0 0 0 2px var(--color-accent)', backgroundColor: 'var(--color-accent-soft)' },
        { boxShadow: '0 0 0 2px transparent', backgroundColor: 'transparent' },
      ], { duration: 1100, easing: 'ease-out' })
    }
  }
  const MAX_EARLIER_HOPS = 5
  const GLIDE_MS = 1500  // the longest a smooth jump takes
  const jumpPrompt = (dir: 1 | -1) => {
    const el = list.current, body = content.current
    if (!el || !body) return
    const spots = prompts()
    // while a jump still glides it isn't there yet
    if (jumpedPrompt.current && performance.now() - jumpedAt.current > GLIDE_MS
      && !stillThere(spots, jumpedPrompt.current, el.scrollTop, el.clientHeight)) jumpedPrompt.current = null
    const picked = nextPrompt(spots, dir, { jumpedId: jumpedPrompt.current, scrollTop: el.scrollTop, atEnd: atEnd.current })
    if (picked) { jumpTo(picked.id); return }
    if (dir < 0 && state.start > 0) {
      wantEarlier.current = { beforeId: spots[0]?.id ?? null, hops: 0 }
      if (!readingBack) void earlier()
      return
    }
    wantEarlier.current = null
    if (dir > 0 && !atEnd.current) follow()
    toast(spots.length ? (dir > 0 ? t('terminals.history.lastPrompt') : t('terminals.history.firstPrompt')) : t('terminals.history.noPrompts'))
  }
  // what came before is put above: the view stays on the line you were reading (Rows.tsx, keepPlace.ts), and a jump
  // up that asked for it goes on to the prompt it brought
  useLayoutEffect(() => {
    const want = wantEarlier.current
    if (!want || !list.current || !content.current) return
    const spots = prompts()
    const picked = earlierPrompt(spots, want.beforeId)
    if (picked) { jumpTo(picked.id); return }
    if (state.start > 0 && want.hops < MAX_EARLIER_HOPS) {
      wantEarlier.current = { ...want, hops: want.hops + 1 }
      void earlier()
      return
    }
    wantEarlier.current = null
    if (state.start === 0) toast(spots.length ? t('terminals.history.firstPrompt') : t('terminals.history.noPrompts'))
  }, [state.start])  // eslint-disable-line react-hooks/exhaustive-deps

  const fail = (e: CallError) =>  // an agent that has ended is no bug: Continue goes on, and there is no Report
    toast(e.message, { kind: 'error', ...(e.kind === 'agent-ended' ? { report: false } : {}) })
  // a picture pasted into the message box goes up to the cluster and waits above the box, shown small; its path goes
  // with your message when you send it (pasteImage.ts, pictures.tsx)
  const pastePicture = (blob: Blob) => {
    const id = newId()
    // a data: address, not a blob: one: the app's CSP shows pictures only from itself and data: (tauri.conf.json;
    // 2026-12-06, a blob: one showed only "Pasted picture" in the app, though it showed in the browser)
    return during(toBase64(blob).then((data) => {
      const url = pictureUrl(blob.type, data)
      setPics((ps) => [...ps, { id, url, path: null }])
      void during(call<string>('terminals.paste_image', { cluster: tab.cluster, data, kind: blob.type }).then((path) => {
        rememberPicture(tab.cluster, path, url)
        pasted(id, { path })
      }).catch((e: Error) => {
        pasted(id, null)
        toast(e.message || t('terminals.view.couldNotPasteImage'), { kind: 'error' })
      }))
    }))
  }
  const pastePictures = async (blobs: Blob[]) => { for (const b of blobs) await pastePicture(b) }  // in their order
  const unpick = (id: number) => setPics((ps) => ps.filter((x) => x.id !== id))
  // any other file pasted (a PDF, a table) goes to tmp/pasted in the chat's folder, and waits above the box by name
  const [viewing, setViewing] = useState<string | null>(null)
  useBack(() => setViewing(null), !!viewing)
  const pasteId = (id: number) => `${tab.key}:${id}`
  useEvent<{ id: string; percent: number }>('paste-progress', (p) =>
    setFiles((fs) => fs.some((x) => pasteId(x.id) === p.id) ? fs.map((x) => (pasteId(x.id) === p.id ? { ...x, percent: p.percent } : x)) : fs))
  const pasteFile = (from: string | File) => {
    const id = newId()
    const name = typeof from === 'string' ? nameOf(from) : from.name
    setFiles((fs) => [...fs, { id, name, path: null, percent: 0 }])
    const what = typeof from === 'string' ? Promise.resolve({ path: from }) : toBase64(from).then((data) => ({ data, name }))
    void during(what.then((w) => call<string>('terminals.paste_file', { cluster: tab.cluster, folder: state.cwd, id: pasteId(id), ...w }))
      .then((path) => pasted(id, { path }))
      .catch((e: Error) => {
        pasted(id, null)
        toast(t('terminals.chat.file.couldNotPaste', { error: e.message }), { kind: 'error' })
      }))
  }
  // the same from the picture button and for files dropped on the chat
  const picker = useRef<HTMLInputElement>(null)
  const [dropping, setDropping] = useState(false)
  // the desktop app's window takes dropped files itself and gives their paths
  const dropTo = useRef({ ok: false, add: pasteFile })
  dropTo.current = { ok: shown && !terminal && !over, add: pasteFile }
  useEffect(() => {
    if (!inTauri) return
    let off: (() => void) | undefined
    let gone = false
    import('@tauri-apps/api/webview').then(({ getCurrentWebview }) => getCurrentWebview().onDragDropEvent((ev) => {
      const p = ev.payload, ok = dropTo.current.ok
      if (p.type === 'enter') setDropping(ok && p.paths.length > 0)
      else if (p.type === 'leave') setDropping(false)
      else if (p.type === 'drop') {
        setDropping(false)
        if (ok) p.paths.forEach((x) => dropTo.current.add(x))
      }
    })).then((f) => { if (gone) f(); else off = f }).catch(noted('Could not listen for files dropped on the chat'))
    return () => { gone = true; off?.() }
  }, [])
  const addFiles = (list: FileList | null) => {
    const all = Array.from(list ?? [])
    void pastePictures(all.filter((f) => imageIn([f]) === 0))
    all.filter((f) => imageIn([f]) !== 0).forEach(pasteFile)
    input.current?.focus()
  }
  const canDrop = (e: DragEvent) => !phone && !over && e.dataTransfer.types.includes('Files')
  const onPaste = (e: PasteEvent<HTMLTextAreaElement>) => {
    const inside = filesIn(e.clipboardData)  // read now: a paste's data is gone once this returns
    const pictures = picturesIn(e.clipboardData)
    if (pictures.length) {
      e.preventDefault()
      void pastePictures(pictures)
      inside.filter((f) => !f.type.startsWith('image/')).forEach(pasteFile)  // a PDF copied along with them
      return
    }
    const text = e.clipboardData.getData('text/plain')
    const box = e.currentTarget
    if (inside.length) {
      e.preventDefault()
      void copiedFiles().then((paths) => (paths.length ? paths : inside).forEach(pasteFile))
    } else if (inTauri && maybeCopied(e.clipboardData)) {
      e.preventDefault()
      void copiedFiles().then((paths) => { if (paths.length) paths.forEach(pasteFile)
        else void (text ? Promise.resolve(text) : readClipboard()).then((s) => { if (s) typeInto(box, s, setDraft) })
      })
    } else if (mayHoldPicture(e.clipboardData)) void readImage().then(async (b) => {  // some webviews give a paste no picture
      if (b) pastePicture(b)
      else (await copiedFiles()).forEach(pasteFile)
    })
  }
  // the same function from draw to draw: a new one would draw every link and path in the chat again (Open's users)
  const opening = useRef({ cluster: tab.cluster, cwd: state.cwd, go, toast })
  useLayoutEffect(() => { opening.current = { cluster: tab.cluster, cwd: state.cwd, go, toast } })
  // a web page, Markdown, a PDF or a picture shows in the file viewer first (Open in Code is there); one at a line: Code
  const open = useCallback((s: Spot) => {
    const o = opening.current
    void openSpot(o.cluster, o.cwd, s, o.go, (text) => o.toast(text), previewable(s.path) && !s.line ? setViewing : undefined)
  }, [setViewing])
  const drop = (p: Pending) => setPending((ps) => ps.filter((x) => x.id !== p.id))
  const [usageAsked, setUsageAsked] = useState(0)  // /usage opens the Usage card
  const submit = (text = draft) => {
    const mine = text === draft  // a command from the / menu leaves what you typed in the box, and its pictures
    if (mine && held(tab).text !== text) return  // gone from the box already: sent by an Enter just before
    const withPics = mine && pics.length > 0
    const withOther = mine && files.length > 0
    if (withPics && !text.trim()) { toast(t('terminals.chat.picture.addWords')); return }  // a path alone: an attachment Claude names [Image #1]
    if (withOther && !text.trim()) { toast(t('terminals.chat.file.addWords')); return }
    const going = withOther && files.find((x) => !x.path)
    if (going) { toast(t('terminals.chat.file.uploading', { name: going.name })); return }
    if (withPics && pics.some((x) => !x.path)) { toast(t('terminals.chat.picture.uploading')); return }
    const said = withPics ? withPictures(text, pics.map((x) => x.path ?? '')) : text.trim()
    const msg = withOther ? withFiles(said, files.map((x) => x.path ?? '')) : said
    if (!msg) return
    if (tab.cluster && opensUsage(msg, agent.commands)) {  // more than the command itself stays in the box
      setUsageAsked((n) => n + 1)
      if (mine && !/\s/.test(msg)) setDraft('')
      return
    }
    if (phone && needsTerminal(msg, agent.commands)) {  // its menu needs the terminal, which the phone doesn't have
      toast(t('terminals.chat.view.phoneMenu', { command: msg.split(/\s/)[0] }))
      return
    }
    const p = pends(msg) ? pend(msg, shownItems, pending, Date.now(), `pending-${newId()}`, state) : null
    if (p) { setPending((ps) => [...ps, p]); setNow(p.at) }
    // not sent (a question or a menu is open): your text comes back to the box, never lost, and its copy goes
    const kept = pics, keptFiles = files
    const keep = (e: Error) => {
      setDraft((d) => mine ? backInto(d, text.trim()) : d.trim() ? d : text.trim())  // also when this view is gone
      if (withPics) setPics((ps) => [...kept, ...ps])
      if (withOther) setFiles((fs) => [...keptFiles, ...fs])
      if (p) drop(p)
      fail(e)
    }
    const back = gaveBack(state.events, given) || hookBlocked(state.events)
    const place = mine ? takesPlaceOf(given, editing.current, msg, back) : ''
    if (needsTerminal(msg, agent.commands)) {
      void during(send(msg, place).then(onTerminal).catch(keep))
      toast(t('terminals.chat.view.commandMenu'))
    } else {
      void during(send(msg, place).catch(keep))
    }
    if (mine) {  // what went, and nothing that came in from another window meanwhile
      setDraft((d) => d === text ? '' : d)
      setPics((ps) => ps.filter((x) => !kept.some((k) => k.id === x.id)))
      setFiles((fs) => fs.filter((x) => !keptFiles.some((k) => k.id === x.id)))
    }
    sent.current = { text: msg, at: Date.now(), seen: false }
    follow()  // what you send always takes you to the end
  }
  const strip = (pics.length > 0 || files.length > 0) && (  // what you pasted, small, above your words: a click shows it, x takes it out
    <div className={`flex flex-wrap gap-2 ${phone ? 'px-1 pt-1.5' : 'pt-1.5'}`}>
      {pics.map((x) => <Thumb key={x.id} cluster={tab.cluster} path={x.path ?? ''} url={x.url} busy={!x.path} onRemove={() => unpick(x.id)} />)}
      {files.map((x) => <FileChip key={x.id} name={x.name} busy={!x.path} percent={x.percent} onOpen={() => setViewing(x.path)}
        onRemove={() => setFiles((fs) => fs.filter((f) => f.id !== x.id))} />)}
    </div>
  )
  const working = !!screen?.busy && !state.error  // cut off: nobody knows if it still works
  useEffect(() => {  // the / menu closes as any menu does: Esc, or a click beside it
    if (!slash) return
    const away = (e: MouseEvent) => { if (!(e.target as Element).closest?.('[data-slash]')) setSlash(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setSlash(false) }
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc)
    return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', esc) }
  }, [slash])
  /** Esc in the message box: closes what is open over the chat, else stops the agent while it works, as in its own
   *  terminal. */
  const escape = (e: KeyPress<HTMLTextAreaElement>) => {
    if (composing(e) || slash || menuAt) return  // theirs
    if (document.querySelector('[role="menu"], [role="dialog"], [role="alertdialog"]')) return
    if (finding) closeFind()
    else if (working && !e.repeat) { sent.current = null; stop().catch(fail) }
  }
  const command = (c: string) => {
    setSlash(false)
    if (!agent.controls || (c !== '/model' && c !== '/effort')) submit(c)  // ChatGPT's /model: its menu, in the terminal
    else if (!draft.trim()) setDraft(c + ' ')
    else toast(c === '/model' ? t('terminals.chat.view.staysPickModel') : t('terminals.chat.view.staysPickEffort'))
  }

  // the box grows smoothly with what you write, up to a few lines (132px on phone, 180px on desktop)
  useLayoutEffect(() => {
    const el = input.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, phone ? 132 : 180)}px`
  }, [draft, phone, shown])  // shown: it has no height while the chat is hidden

  // ChatGPT: its own picker (a model, then a reasoning level) opens as cards here. The model and level come from
  // the line under its box, which goes away while it works: the last ones seen stay (2026-12-01: "Model Pick", greyed)
  const seenUsing = useRef<{ model?: string; effort?: string }>({})
  if (screen?.using?.model) seenUsing.current = screen.using
  const shownUsing = seenUsing.current
  const codexBusy = wait || !!screen?.ask || !!screen?.busy
  const [codexList, setCodexList] = useState<CodexModel[]>([])
  useEffect(() => {
    if (agent.id !== 'codex') return
    call<CodexModel[]>('chat.codex_models', { cluster: tab.cluster }).then(setCodexList).catch(() => setCodexList([]))
  }, [agent.id, tab.cluster])
  const [codexPick, setCodexPick] = useState<{ model?: string; effort?: string }>({})  // until the footer says it
  useEffect(() => { setCodexPick({}) }, [shownUsing.model, shownUsing.effort])
  // under its box stands what the next message uses; while that isn't known, what the latest turn in its file used
  const codexSays = shownUsing.model ?? used.model
  const codexNow = codexPick.model || codexSlug(codexList, codexSays) || codexSays
  const codexEffort = codexPick.effort || effortValue(shownUsing.effort ?? used.effort)
  const codexGo = (line: string, pick: { model?: string; effort?: string }) => {
    if (codexBusy) {
      toast(screen?.busy ? t('terminals.chat.view.codexWorking') : t('terminals.chat.view.codexAnswerFirst'))
      return
    }
    setCodexPick(pick)
    send(line).catch((e: Error) => { setCodexPick({}); fail(e) })
  }
  // a model the list doesn't have: its levels aren't known, so none of another model's are offered
  const codexLevels = effortChoices(codexNow ? codexList.find((x) => x.slug === codexNow) : codexList[0])
  const codexMenus = codexList.length > 0 && <>
    <Menu label={t('terminals.chat.view.model')} value={codexNow} choices={modelChoices(codexList, codexNow)} note={t('terminals.chat.view.sends', { command: '/model', who })}
      onPick={(v) => {
        const m = codexList.find((x) => x.slug === v)
        if (m) codexGo(modelLine(m, codexEffort), { model: v })
      }} />
    {codexLevels.length > 0 && (
      <Menu label={t('terminals.chat.view.effort')} value={codexEffort} choices={codexLevels}
        note={t('terminals.chat.view.sends', { command: '/model', who })} onPick={(v) => codexGo(effortLine(v), { effort: v })} />)}
  </>
  const codexModel = (
    <button type="button" aria-disabled={codexBusy} onClick={() => {
      if (codexBusy) toast(screen?.busy ? t('terminals.chat.view.codexWorking') : t('terminals.chat.view.codexAnswerFirst'))
      else send('/model').catch(fail)
    }} title={t('terminals.chat.view.codexPick')}
      className={`flex shrink-0 items-center gap-1.5 rounded-lg border border-line-strong text-sm hover:bg-hover
        ${phone ? 'h-9 px-3' : 'h-8 px-2.5'}`}>
      <span className="text-dim">{t('terminals.chat.view.model')}</span>
      <b className="font-semibold">{codexSays || 'ChatGPT'}</b>
      {(shownUsing.effort ?? used.effort) && <><span className="text-dim">·</span><b className="font-semibold">{shownUsing.effort ?? used.effort}</b></>}
      <ChevronDown size={12} className="text-dim" />
    </button>
  )
  const [agyList, setAgyList] = useState<AgentModel[]>(AGY_FALLBACK)
  const [cursorList, setCursorList] = useState<AgentModel[]>(CURSOR_FALLBACK)
  useEffect(() => {
    if (agent.id === 'agy') {
      call<AgentModel[]>('chat.agy_models', { cluster: tab.cluster }).then((m) => m.length && setAgyList(m))
        .catch(() => {})  // quiet: built-in AGY_FALLBACK list already shown
    } else if (agent.id === 'cursor') {
      call<AgentModel[]>('chat.cursor_models', { cluster: tab.cluster }).then((m) => m.length && setCursorList(m))
        .catch(() => {})  // quiet: built-in CURSOR_FALLBACK list already shown
    }
  }, [agent.id, tab.cluster])
  const [otherModel, setOtherModel] = useState('')
  const [otherEffort, setOtherEffort] = useState('')
  const unswitched = (e: Error) => { setOtherModel(otherModel); setOtherEffort(otherEffort); fail(e) }  // refused: as it was
  const otherList = agent.id === 'agy' ? agyList : cursorList
  const otherActive = otherList.find((x) => x.slug === otherModel) ?? otherList[0]
  const otherEfforts = agentEffortChoices(otherActive)
  // the bar is always one row: with less room its words go first, then what the tab above says too
  const bar = useRef<HTMLDivElement>(null)
  const [wide, setWide] = useState<'all' | 'icons' | 'tight' | 'tiny'>('all')
  const tight = wide === 'tight' || wide === 'tiny'
  useLayoutEffect(() => {
    if (!bar.current || typeof ResizeObserver === 'undefined') return
    const el = bar.current
    const sized = new ResizeObserver(() => {
      const w = el.offsetWidth
      if (w) setWide(w < BAR_TINY ? 'tiny' : w < BAR_TITLE ? 'tight' : w < BAR_WORDS ? 'icons' : 'all')
    })
    sized.observe(el)
    return () => sized.disconnect()
  }, [phone])
  const otherMode = OTHER_MODES[screen?.mode ?? '']
  const modeGroup = (
    <div role="group" aria-label={t('terminals.chat.view.permissionMode')} className="flex shrink-0 rounded-lg border border-line-strong p-0.5">
      {otherMode && <span role="status" title={otherMode.note(who)} className={`flex items-center rounded-md px-2.5 text-sm font-semibold ${
        otherMode.warn ? 'bg-warn-bg text-warn' : 'bg-selected'}`}>{otherMode.label()}</span>}
      {MODES.map((m) => (
        <button key={m.value} title={wait ? t('terminals.chat.view.stillStarting', { who }) : m.note} aria-pressed={screen?.mode === m.value}
          disabled={wait || !!switching}
          onClick={() => {
            setSwitching(m.value as Mode)
            mode(m.value as Mode).catch(fail).finally(() => setSwitching(null))
          }}
          className={`${phone ? 'h-8 px-3' : 'h-7 px-2.5'} rounded-md text-sm disabled:cursor-default ${switching === m.value
            ? 'animate-pulse bg-hover' : screen?.mode === m.value ? 'bg-selected font-semibold'
            : wait ? 'text-dim opacity-60' : 'text-dim hover:bg-hover'}`}>
          {m.label}</button>
      ))}
    </div>
  )
  // where the bar has no room for the four side by side: the one that is on, with the others in its list
  const modes = phone || wide === 'all' ? modeGroup : <>
    {otherMode && <span role="status" title={otherMode.note(who)} className={`flex h-8 shrink-0 items-center rounded-lg px-2.5 text-sm font-semibold ${
      otherMode.warn ? 'bg-warn-bg text-warn' : 'bg-selected'}`}>{otherMode.label()}</span>}
    <Menu label={t('terminals.chat.view.permissionMode')} value={switching ?? screen?.mode ?? ''} choices={MODES} busy={wait || !!switching}
      brief={t('terminals.chat.view.mode')} note={t('terminals.chat.view.modeNote', { who })} right
      onPick={(v) => {
        setSwitching(v as Mode)
        mode(v as Mode).catch(fail).finally(() => setSwitching(null))
      }} />
  </>
  const extraControls = (agent.id === 'agy' || agent.id === 'cursor') && <>
    <Menu label={t('terminals.chat.view.model')} value={otherModel || (otherList.find((x) => x.name === screen?.using?.model)?.slug ?? '')} choices={agentModelChoices(otherList)}
      note={t('terminals.chat.view.sends', { command: '/model', who })}
      onPick={(v) => {
        const picked = otherList.find((x) => x.slug === v)
        if (picked) {
          const nextEffort = picked.efforts.some((e) => e.value === otherEffort) ? otherEffort : picked.default
          setOtherModel(v)
          setOtherEffort(nextEffort)
          send(agentModelCommand(picked, nextEffort)).catch(unswitched)
        }
      }} />
    {otherEfforts.length > 0 && (
      <Menu label={t('terminals.chat.view.effort')} value={otherEffort || otherActive?.default || ''} choices={otherEfforts}
        note={t('terminals.chat.view.sends', { command: agent.id === 'agy' ? '/effort' : '/model', who })}
        onPick={(v) => {
          setOtherEffort(v)
          if (otherActive && otherModel) send(agentModelCommand(otherActive, v)).catch(unswitched)
          else if (agent.id === 'agy') send(`/effort ${v}`).catch(unswitched)
          else if (otherActive) send(agentModelCommand(otherActive, v)).catch(unswitched)
        }} />
    )}
    {agent.id === 'agy' && modes}
  </>
  const controls = agent.id === 'codex' ? (codexMenus || codexModel) : agent.controls && <>
        <Menu label={t('terminals.chat.view.model')} value={model || picked.model || modelFamily(used.model)} choices={modelsNow(used.model)}
          note={t(phone ? 'terminals.chat.view.modelDefaultPhone' : 'terminals.chat.view.modelDefault', { who })}
          onPick={(v) => { setModel(v); send(`/model ${v}`).catch((e: Error) => { setModel(''); fail(e) }) }} />
        <Menu label={t('terminals.chat.view.effort')} value={effort || picked.effort || used.effort} choices={EFFORTS}
          note={t(phone ? 'terminals.chat.view.effortDefaultPhone' : 'terminals.chat.view.effortDefault', { who })}
          onPick={(v) => { setEffort(v); send(`/effort ${v}`).catch((e: Error) => { setEffort(''); fail(e) }) }} />
        {modes}
        </>
  // what one job can ask for on this cluster: Usage › Limits, a page change like the sidebar's (not a window)
  const limits = tab.cluster && (
    <button type="button" onClick={() => openLimits(go, tab.cluster)} title={t('terminals.chat.view.limitsTip')}
      className={`flex shrink-0 items-center gap-1.5 rounded-lg border border-line-strong px-2.5 text-sm text-dim
        hover:bg-hover hover:text-text ${phone ? 'h-9 whitespace-nowrap active:bg-pressed' : 'h-8'}`}>
      <Gauge size={14} aria-hidden /><span className="group-data-narrow/bar:sr-only">{t('terminals.chat.view.limits')}</span>
    </button>
  )
  // start the agent again in this session, same chat; not once the session is over (its card offers Continue)
  const restart = offersRestart(tab, over) && <RestartButton tab={tab} who={who} phone={phone} />
  const usage = tab.cluster && <UsagePopover cluster={tab.cluster} agentId={agent.id} agentName={who} phone={phone}
    asked={usageAsked} shown={barShown} useBack={useBack} />
  // Turbo (owner, 2026-12-08): the clusters this project's runs use, picked in a window; the picks go into the chat
  const { clusters } = useClusters()
  const [turbo, setTurbo] = useState(false)
  const severalOn = useSeveral()
  const runClusters = severalOn && !phone && hasSeveralClusters(clusters) && tab.cluster && state.cwd && (agent.id === 'claude' || agent.id === 'codex')
  // what is needed now and then is behind one button, so that the bar keeps to one row
  const { restart: restartNow, going: restarting, asks: restartAsks } = useRestart(tab, who)
  const [moreAt, setMoreAt] = useState<{ x: number; y: number } | null>(null)
  const moreItems: MenuItem[][] = [
    tight && !terminal ? [{ label: t('terminals.history.previousPrompt'), onClick: () => jumpPrompt(-1) },
      { label: t('terminals.history.nextPrompt'), onClick: () => jumpPrompt(1) }] : [],
    [...(runClusters ? [{ label: t('terminals.chat.runClusters.menu'), onClick: () => setTurbo(true) }] : []),
      ...(tab.cluster ? [{ label: t('terminals.chat.view.limits'), onClick: () => openLimits(go, tab.cluster) }] : [])],
    restart ? [{ label: t('terminals.chat.restart.menu', { who }), onClick: restartNow }] : [],
  ]
  const more = moreItems.some((part) => part.length) && (
    <button type="button" aria-label={t('terminals.chat.view.more')} title={t('terminals.chat.view.more')} aria-haspopup="menu"
      aria-expanded={!!moreAt} disabled={restarting}
      onClick={(e) => { const at = e.currentTarget.getBoundingClientRect(); setMoreAt({ x: at.right - 200, y: at.bottom + 4 }) }}
      className="grid size-8 shrink-0 place-items-center rounded-lg border border-line-strong text-dim hover:bg-hover hover:text-text">
      {restarting ? <Loader2 size={15} className="animate-spin" aria-hidden /> : <Ellipsis size={15} aria-hidden />}
    </button>
  )
  // Prompts up/down, as the Terminal tab's history bar has them; one bordered group as tall as the buttons beside it
  const promptButton = (Icon: typeof ArrowUp, label: string, dir: 1 | -1) => (
    <button type="button" aria-label={label} title={label} onClick={() => jumpPrompt(dir)}
      className={`grid shrink-0 place-items-center rounded-md text-dim transition-colors duration-90 hover:bg-hover hover:text-text
        active:bg-pressed ${phone ? 'size-8' : 'size-7'}`}>
      <Icon size={phone ? 16 : 15} aria-hidden />
    </button>
  )
  const promptNav = (
    <div role="group" aria-label={t('terminals.history.prompts')}
      className={`flex shrink-0 items-center gap-0.5 rounded-lg border border-line-strong px-0.5 ${phone ? 'h-9' : 'h-8'}`}>
      {promptButton(ArrowUp, t('terminals.history.previousPrompt'), -1)}
      {promptButton(ArrowDown, t('terminals.history.nextPrompt'), 1)}
      {!phone && <span className="pr-2 pl-0.5 text-sm text-dim select-none group-data-narrow/bar:sr-only">{t('terminals.history.prompts')}</span>}
    </div>
  )
  const small = phone ? 'h-10 px-3.5 text-sm active:bg-pressed' : 'h-8 px-3 text-sm'  // a button in a card

  return (
    <Find.Provider value={q}>
    <Who.Provider value={who}>
    <Open.Provider value={open}>
    <Phone.Provider value={phone}>
    <Over.Provider value={over}>
    <Where.Provider value={tab.cluster}>
    <Folder.Provider value={state.cwd ?? ''}>
    <View.Provider value={setViewing}>
    <Back.Provider value={useBack}>
    <Opened.Provider value={opened}>
    <div className={terminal ? 'relative z-[6] flex shrink-0 flex-col bg-window [&>*:not(:first-child)]:hidden'
      : `absolute inset-0 z-[6] flex-col bg-view ${shown ? 'flex' : 'hidden'}`}>
      {phone ? (
        // one row: Chat | Terminal, then Claude's switches (they scroll sideways), or where the chat runs. The tab bar
        // above already names the chat.
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line pl-3">
          {toggle}
          {promptNav}
          {controls
            ? <div className="flex min-w-0 flex-1 items-center gap-2 overflow-x-auto pr-3 [scrollbar-width:none]">{controls}{limits}{usage}{restart}</div>
            : <><div className={`min-w-0 flex-1${limits || restart ? '' : ' pr-3'}`}>{title}</div>
              {(limits || restart) && <div className="flex shrink-0 gap-2 pr-3">{limits}{usage}{restart}</div>}</>}
        </div>
      ) : (
      <div ref={bar} data-narrow={wide === 'all' ? undefined : ''} data-tiny={wide === 'tiny' ? '' : undefined}
        className="group/bar flex shrink-0 items-center gap-2 border-b border-line px-4 py-2 data-narrow:gap-1.5 data-narrow:px-3 data-narrow:py-1.5 data-tiny:gap-1 data-tiny:px-2">
        {toggle}
        <div className="min-w-0 flex-1 basis-0">{title}</div>
        {terminal ? <div ref={slot} className="flex shrink-0 items-center gap-1.5" /> : !tight && promptNav}
        {controls}{extraControls}
        {usage}
        {more}
        {moreAt && <ContextMenu x={moreAt.x} y={moreAt.y} sections={moreItems} onClose={() => setMoreAt(null)} />}
        {restartAsks}
      </div>
      )}
      {viewing && <FileView cluster={tab.cluster} path={viewing} phone={phone} onClose={() => setViewing(null)}
        onCode={phone ? undefined : () => { setViewing(null); void openSpot(tab.cluster, state.cwd, { path: viewing }, go, (text) => toast(text)) }}
        onFolder={phone ? undefined : () => { setViewing(null); go('files', { cluster: tab.cluster, path: parent(resolve(viewing, state.cwd)) }) }} />}
      {turbo && <RunClustersDialog cluster={tab.cluster} folder={state.cwd} onClose={() => setTurbo(false)}
        onSend={(message) => submit(message)} />}

      <div ref={area} className="relative min-h-0 flex-1"
        onDragOver={(e) => { if (canDrop(e)) { e.preventDefault(); setDropping(true) } }}
        onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropping(false) }}
        onDrop={(e) => { if (!canDrop(e)) return; e.preventDefault(); setDropping(false); addFiles(e.dataTransfer.files) }}>
      {dropping && <div className="pointer-events-none absolute inset-2 z-20 grid place-items-center rounded-xl border-2 border-dashed border-accent bg-window/85">
        <span className="flex items-center gap-2 text-lg font-semibold"><ImagePlus size={22} aria-hidden />{t('terminals.chat.picture.drop')}</span></div>}
      {menuAt && <ContextMenu x={menuAt.x} y={menuAt.y} sections={menuAt.items} onClose={() => setMenuAt(null)} />}
      {finding && <TextFind input={findBox} query={query} hit={{ n: Math.max(hitAt, 0), total: hits.total }} onQuery={setQuery} onStep={step}
        onClose={closeFind} counting={!hits.done} note={state.start > 0 && (  // only what was read is searched: said, with a way on
          <div className="flex flex-wrap items-center gap-x-2 px-1.5 pt-1 text-xs text-dim">
            {t('terminals.chat.view.findLoaded')}
            <button type="button" onClick={() => void earlier()} disabled={readingBack} className="text-accent-text hover:underline disabled:opacity-60">
              {t(readingBack ? 'terminals.chat.view.earlierReading' : 'terminals.chat.view.findEarlier')}</button>
          </div>
        )} />}
      <div ref={list} data-list className="h-full overflow-y-auto select-text overscroll-contain [overflow-anchor:none]" onContextMenu={(e) => {
          // our own menu: the web view's offered "Copy Link Location" for a path, which copied the page's own
          // address (2026-12-01). A path: copy it or open it; a link: copy or open; a selection: copy it
          const a = (e.target as HTMLElement).closest<HTMLElement>('a[data-spot], a[data-url]')
          const picked = rows.current?.picked() ?? window.getSelection()?.toString() ?? ''
          const items = chatMenu(a?.dataset.spot ? JSON.parse(a.dataset.spot) as Spot : null, a?.dataset.url ?? '', picked,
            { copy: (text) => void Promise.resolve(copyText(text)).then(() => toast(t('common.copied'))).catch(() => toast(t('common.couldNotCopy'))), open,
              link: (u) => void openLink(u), inProfile: chromeProfilesListed() ? (u) => void pickProfile(u) : undefined })
          if (!items.length) return
          e.preventDefault()
          setMenuAt({ x: e.clientX, y: e.clientY, items })
        }}
        onCopy={(e) => {  // Select all, then Copy: also the rows that are not in the page
          const picked = rows.current?.picked() ?? null
          if (picked === null) return
          e.preventDefault()
          e.clipboardData.setData('text/plain', picked)
        }}
        onDoubleClick={(e) => {  // a double-click, so a single click still just places the cursor or ends a selection
          if (!dictionary || !content.current) return
          const w = wordUnder(e, content.current)
          if (w) setWord(w)
        }}
        onScroll={(e) => {
          const el = e.currentTarget
          if (!el.clientHeight) return  // hidden: no place to follow
          const gap = el.scrollHeight - el.scrollTop - el.clientHeight
          const up = el.scrollTop < lastTop.current - 1  // ours only goes down: up is you (or the end moving up)
          lastTop.current = el.scrollTop
          if (gliding.current && !up) { if (gap < 2) gliding.current = false; return }
          gliding.current = false
          atEnd.current = gap < 80
          if (atEnd.current) setBelow(false)
          setAway(!atEnd.current)
          if (up && el.scrollTop < 120 && state.start > 0 && !readingBack) void earlier()  // at the top: what came before
        }}
        /* you scrolling (the wheel, a touch, a drag on the bar, keys) ends a glide of ours: from there you decide */
        onWheel={(e) => { if (e.deltaY < 0) gliding.current = false }}
        /* the dictionary card stays by its word: you scrolling away closes it (new messages coming in don't) */
        onWheelCapture={() => { if (word) setWord(null); clearPromptJump() }}
        onPointerDownCapture={clearPromptJump}
        onTouchStart={clearPromptJump}
        onPointerDown={() => { gliding.current = false }}
        onKeyDown={() => { gliding.current = false; clearPromptJump() }}>
        <div ref={content} className={`mx-auto flex w-full max-w-[820px] flex-col gap-3.5 ${phone ? 'px-3 pt-3' : 'px-6 pt-5'} ${over ? phone ? 'pb-52' : 'pb-24' : 'pb-3'}`}>
          {state.unknown && phone && (
            <div className="rounded-xl border border-line bg-card p-4 text-sm">
              {t('terminals.chat.view.unknownPhone')}
            </div>
          )}
          {state.unknown && !phone && (
            <div className="rounded-xl border border-line bg-card p-4 text-sm">
              {t('terminals.chat.view.unknown')}
              <div className="mt-3"><button onClick={onTerminal} className={`${small} rounded-lg border border-line-strong hover:bg-hover`}>{t('terminals.chat.view.openTheTerminal')}</button></div>
            </div>
          )}
          {state.waiting && !state.unknown && !ask && !left.length && <div className="py-10 text-center text-sm text-dim">
            {screen?.box && agent.ready ? agent.ready : agent.waiting}</div>}
          {!state.waiting && wait && (screen?.lost ? (
            <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-card p-3.5 text-sm">
              <span className="min-w-0 flex-1">{t('terminals.chat.view.lost', { who })}</span>
              {!phone && <button onClick={onTerminal} className={`${small} rounded-lg border border-line-strong hover:bg-hover`}>{t('terminals.chat.view.openTheTerminal')}</button>}
            </div>
          ) : (
            <div className="chat-fade flex justify-center py-4">
              <div className="inline-flex items-center gap-2.5 rounded-full border border-line bg-card px-4 py-1.5 text-sm shadow-[0_1px_2px_rgb(0_0_0/0.04)]">
                <span className="dot-pulse size-2 rounded-full bg-[var(--color-orange)] text-[var(--color-orange)]" />
                <span className="chat-shimmer">{t('terminals.chat.view.starting', { who })}</span>
              </div>
            </div>
          ))}
          {screen?.ended && !over && (
            <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-card p-3.5 text-sm">
              <span className="min-w-0 flex-1">{t('terminals.chat.view.agentEnded', { who })}</span>
              {offersRestart(tab, over) && <RestartButton tab={tab} who={who} phone={phone} label={t('common.continue')} />}
            </div>
          )}
          {state.trimmed && <div data-earlier className="text-center text-xs text-dim">
            {state.start > 0 ? t(readingBack ? 'terminals.chat.view.earlierReading' : 'terminals.chat.view.earlierScroll')
              : t('terminals.chat.view.earlier')}</div>}
          <Rows ref={rows} items={shownItems} shown={shown} follows={atEnd} gliding={gliding} more={state.trimmed}
            draw={(it, still) => <Row it={it} rise={still ? '' : rise(it.id)} />} onDrawn={markHit}
            onMoved={(by) => { lastTop.current += by }} />
          {state.apart && (
            <div role="status" className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-card p-3.5 text-sm">
              <span className="min-w-0 flex-1">{t(state.apart === 'new' ? 'terminals.chat.view.apartNew' : 'terminals.chat.view.apartUnsure')}</span>
              {state.apart === 'unsure' && !phone && <button onClick={onTerminal} className={`${small} rounded-lg border border-line-strong hover:bg-hover`}>{t('terminals.chat.view.openTheTerminal')}</button>}
            </div>
          )}
          {left.map((p) => (  // yours, on its way: dimmed until Claude's file has it, then that one stands here
            <div key={p.id} data-prompt={p.id} className={`chat-in flex ${phone ? 'max-w-[88%]' : 'max-w-[78%]'} flex-col items-end gap-1 rounded-2xl self-end`}>
              <Said text={p.text} className="rounded-2xl rounded-br-md border border-line/70 bg-control px-4 py-2.5 whitespace-pre-wrap opacity-60 [overflow-wrap:anywhere]" />
              <span className="flex items-center gap-1.5 text-xs text-dim">
                {(!p.fate || p.fate === 'checking') && <span className="size-1.5 shrink-0 animate-pulse rounded-full bg-[var(--color-orange)]" aria-hidden />}
                <span className={!p.fate || p.fate === 'checking' ? 'chat-shimmer' : ''}>{pendingNote(p, !!screen?.busy, now, who, done)}</span>
                {(p.fate === 'notSent' || p.fate === 'unsure') && <CopyButton text={p.text} beside />}
                {p.fate === 'unsure' && (
                  <button aria-label={t('terminals.view.dismiss')} title={t('terminals.view.dismiss')} onClick={() => drop(p)}
                    className={`grid shrink-0 place-items-center rounded-md hover:bg-hover hover:text-text ${phone ? 'size-9' : 'size-6'}`}><X size={14} /></button>)}</span>
            </div>
          ))}
          {ask && (
            <div key={askId} className={`flex flex-col gap-2.5 rounded-xl border p-3.5 ${ask.permission ? 'border-warn/50 bg-warn-bg' : 'border-accent/40 bg-accent-soft'}${rise(askId)}`}>
              <div className="font-semibold">{ask.question}</div>
              <AskDetail ask={ask} phone={phone} />
              <AskAnswers ask={ask} tabKey={tab.key} who={who} phone={phone} looked={looked(tab.key, ask.id)} press={key} write={answer} fail={fail} />
              {ask.menu && phone ? (
                <div className="flex flex-col gap-2">
                  <p className="m-0 text-sm text-dim">{t('terminals.chat.view.menuOpenPhone', { who })}</p>
                  <button onClick={() => closeMenu().catch(fail)} className={`${small} self-start rounded-lg border border-line-strong bg-window`}>{t('terminals.chat.view.closeMenu')}</button>
                </div>
              ) : ask.menu ? (
                <div className="flex flex-col gap-2">
                  <p className="m-0 text-sm text-dim">{t('terminals.chat.view.menuOpen', { who })}</p>
                  <div className="flex flex-wrap gap-2">
                    <button onClick={onTerminal} className={`${small} rounded-lg border border-line-strong bg-window hover:bg-hover`}>{t('terminals.chat.view.openInTerminal')}</button>
                    <button onClick={() => closeMenu().catch(fail)} className={`${small} rounded-lg border border-line-strong bg-window hover:bg-hover`}>{t('terminals.chat.view.closeMenu')}</button>
                  </div>
                </div>
              ) : !phone && <button onClick={onTerminal} className="self-start text-sm text-dim underline hover:text-text">{t('terminals.chat.view.openInTerminal')}</button>}
            </div>
          )}
          {working && (
            <div className="chat-fade chat-working-pill inline-flex w-fit flex-wrap items-center gap-2 rounded-full border border-line bg-card px-3.5 py-1.5 text-sm text-dim shadow-[0_1px_2px_rgb(0_0_0/0.04)]">
              <span className="typing" aria-hidden="true"><span /><span /><span /></span>{t('terminals.chat.view.working', { who })}
              {/* on a phone Stop sits beside Send */}
              {!phone && <button onClick={() => { sent.current = null; stop().catch(fail) }} className="ml-1 rounded-full border border-line-strong px-2.5 py-0.5 text-xs font-medium text-text transition-colors hover:bg-hover active:scale-95">{t('terminals.chat.view.stop')}</button>}
              {screen.background && (
                <button onClick={() => background().catch(fail)} title={t('terminals.chat.view.backgroundTip', { who })}
                  className={`rounded-full border border-line-strong text-text transition-colors hover:bg-hover ${phone ? 'h-9 px-3 text-sm' : 'px-2.5 py-0.5 text-xs'}`}>{t('terminals.chat.view.runInBackground')}</button>
              )}
            </div>
          )}
          {state.error && !over && (  // the next look comes by itself; what the system said is one click away
            <div role="status" className="text-sm text-dim">
              <span className="mr-2 inline-block size-2 animate-pulse rounded-full bg-[var(--color-orange)]" aria-hidden />
              {t('terminals.chat.view.lostTouch')}
              <details className="mt-1 text-xs"><summary className="cursor-pointer">{t('terminals.chat.view.lostTouchWhy')}</summary>
                <span className="[overflow-wrap:anywhere]">{state.error}</span></details>
            </div>
          )}
        </div>
      </div>
      {word && dictionary && area.current && <WordCard key={word.word} pick={word} box={area.current} onClose={() => setWord(null)} />}
      {(below || away) && (  // new messages at the end, or just the end: one round arrow back to it, no words on it
        // (2026-12-15, the owner with a screenshot of a round arrow: "it should be like this, no text"); the words
        // stay as its name and tip
        <div className="pointer-events-none absolute inset-x-0 bottom-3 z-10 flex justify-center">
          {ask ? (  // an arrow alone didn't say that nothing goes on until you answer
            <button onClick={follow} className={`chat-in pointer-events-auto flex items-center gap-2 rounded-full border border-warn/60 bg-warn-bg
              font-medium text-text shadow-[var(--shadow-menu)] ${phone ? 'h-11 px-4' : 'h-9 px-3.5 text-sm'}`}>
              {t('terminals.chat.view.waitsForYou', { who })}<ArrowDown size={15} aria-hidden /></button>
          ) : <button onClick={follow} aria-label={endLabel} title={endLabel}
            className={`chat-in pointer-events-auto grid place-items-center rounded-full border border-line-strong
              bg-window text-text shadow-[var(--shadow-menu)] hover:bg-hover ${phone ? 'size-10' : 'size-8'}`}>
            <ArrowDown size={phone ? 18 : 16} aria-hidden /></button>}
        </div>
      )}
      </div>

      <div className={`shrink-0 ${phone ? 'border-t border-line px-2 pt-2 pb-2' : 'px-6 pb-4'}`}>
        <div className="relative mx-auto w-full max-w-[820px]">
          {slash && (
            <div role="menu" data-slash aria-label={t('terminals.chat.view.commands')}
              className={`menu-in absolute bottom-full left-0 z-30 mb-2 rounded-xl bg-raised p-1.5 shadow-[var(--shadow-menu)] ${phone
                ? 'right-0 max-h-[50vh] overflow-y-auto' : 'w-96'}`}>
              {agent.commands.filter((c) => !phone || c.now).map((c) => (
                <button key={c.name} role="menuitem" onClick={() => command(c.name)}
                  className={`flex w-full items-baseline gap-3 rounded-lg px-2.5 text-left text-sm hover:bg-hover ${phone
                    ? 'min-h-11 py-2.5 active:bg-pressed' : 'py-2'}`}>
                  <span className="w-20 shrink-0 font-mono text-accent-text">{c.name}</span><span className="text-dim">{c.note}</span>
                </button>
              ))}
              <div className="mt-1 border-t border-line px-2.5 pt-2 pb-1 text-xs text-dim">{phone
                ? t('terminals.chat.view.othersPhone') : t('terminals.chat.view.others')}</div>
            </div>
          )}
          {given && (
            <div className={`mb-2 flex items-center gap-2 rounded-lg bg-accent-soft px-3 py-1.5 text-sm${phone ? ' flex-wrap' : ''}`}>
              <span className={phone ? 'w-full' : 'min-w-0 flex-1'}>{hookBlocked(state.events)
                ? t('terminals.chat.view.hookRefused', { who })
                : gaveBack(state.events, given)
                ? t('terminals.chat.view.gaveBack', { who })
                : tx('terminals.chat.view.unsent', { who, text: <b className="[overflow-wrap:anywhere]">"{given.length > 60 ? `${given.slice(0, 60)}…` : given}"</b> })}</span>
              <button onClick={() => { const was = given; clear().then(() => setDraft((d) => d.trim() === was.trim() ? '' : d)).catch(fail) }}
                className={`shrink-0 rounded-md border border-line-strong bg-window hover:bg-hover ${phone ? 'h-9 px-3' : 'px-2 py-0.5 text-xs'}`}>
                {t('terminals.chat.view.clear')}</button>
              {draft.trim() !== given.trim() && (
                <button onClick={() => { editing.current = given; setDraft(given) }}
                  className={`shrink-0 rounded-md border border-line-strong bg-window hover:bg-hover ${phone ? 'h-9 px-3' : 'px-2 py-0.5 text-xs'}`}>
                  {t('terminals.chat.view.editCopy', { who })}</button>
              )}
            </div>
          )}
          {screen?.warning && screen.warning !== dismissedWarn && (
            <div role="status" className="mb-2 flex items-start gap-2 rounded-lg border border-warn/50 bg-warn-bg px-3 py-2 text-sm">
              <TriangleAlert size={15} className="mt-0.5 shrink-0 text-warn" aria-hidden />
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{screen.warning}</span>
              <button type="button" onClick={() => setDismissedWarn(screen.warning!)} aria-label={t('terminals.view.dismiss')}
                className="shrink-0 rounded-md p-0.5 text-dim hover:bg-hover hover:text-text">
                <X size={14} aria-hidden />
              </button>
            </div>
          )}
          {loginId && loginId !== dismissedLogin && (
            <div role="status" className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-warn/50 bg-warn-bg px-3 py-2 text-sm">
              <TriangleAlert size={15} className="shrink-0 text-warn" aria-hidden />
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{t(phone ? 'terminals.chat.view.loginExpiredPhone' : 'terminals.chat.view.loginExpired', { who })}</span>
              {!phone && (
                <button type="button" onClick={() => submit('/login')}
                  className="shrink-0 rounded-md border border-line-strong bg-window px-2.5 py-1 text-xs font-medium hover:bg-hover">
                  {t('terminals.chat.view.runLogin')}
                </button>
              )}
              <button type="button" onClick={() => setDismissedLogin(loginId)} aria-label={t('terminals.view.dismiss')}
                className="shrink-0 rounded-md p-0.5 text-dim hover:bg-hover hover:text-text">
                <X size={14} aria-hidden />
              </button>
            </div>
          )}
          <AgentsAtWork agents={screen?.agents} phone={phone} />
          {phone && strip}
          <div className={phone ? 'flex items-end gap-1.5 rounded-3xl border border-line-strong bg-window p-1 shadow-[0_1px_3px_rgb(0_0_0/0.06)] transition-shadow focus-within:border-accent/50'
            : 'flex flex-col gap-2 rounded-2xl border border-line-strong bg-window px-3.5 py-2.5 shadow-[0_2px_8px_rgb(0_0_0/0.05)] transition-all focus-within:border-accent/45 focus-within:shadow-[0_0_0_3px_var(--color-accent-soft)]'}>
            {!phone && strip}
            <label htmlFor={`msg-${tab.key}`} className="sr-only">{t('terminals.chat.view.message', { who })}</label>
            {phone && <button data-slash onClick={() => setSlash(!slash)} aria-label={t('terminals.chat.view.commands')} aria-expanded={slash}
              className="size-10 shrink-0 rounded-full font-mono text-dim active:bg-pressed">/</button>}
            <textarea ref={input} id={`msg-${tab.key}`} rows={phone || tight ? 1 : 2} value={draft} dir="auto"
              placeholder={pics.length ? t('terminals.chat.picture.addWords') : files.length ? t('terminals.chat.file.addWords') : t('terminals.chat.view.message', { who })}
              onChange={(e) => setDraft(e.target.value)} onPaste={onPaste}
              onKeyDown={(e) => { if (e.key === 'Escape') { escape(e); return }
                if (!phone && e.key === 'Enter' && !e.shiftKey && !composing(e)) { e.preventDefault(); submit() } }}
              enterKeyHint={phone ? 'enter' : undefined}
              className={`resize-none bg-transparent outline-none placeholder:text-faint ${phone
                ? 'min-h-10 min-w-0 flex-1 py-2 text-[16px] leading-6' : 'leading-[21px]'}`} />
            {phone ? <>
              {screen?.busy && <button onClick={() => { sent.current = null; stop().catch(fail) }} aria-label={t('terminals.chat.view.stopWho', { who })}
                className="flex h-10 shrink-0 items-center gap-1.5 rounded-full border border-line-strong px-3 text-sm active:bg-pressed">
                <Square size={12} fill="currentColor" />{t('terminals.chat.view.stop')}</button>}
              <button onClick={() => submit()} disabled={!draft.trim()}
                className="flex h-10 shrink-0 items-center gap-1 rounded-full bg-accent px-4 text-sm font-semibold text-on-accent transition-transform active:scale-95 disabled:opacity-40">{t('terminals.chat.view.send')}<ArrowUp size={15} /></button>
            </> : (
            <div className="flex items-center gap-1.5">
              <button data-slash onClick={() => setSlash(!slash)} aria-label={t('terminals.chat.view.commands')} aria-expanded={slash}
                className="h-7 min-w-7 rounded-md border border-line-strong px-2 font-mono text-dim transition-colors hover:bg-hover">/</button>
              <button type="button" onClick={() => picker.current?.click()} aria-label={t('terminals.chat.picture.add')} title={t('terminals.chat.picture.add')}
                className="grid h-7 min-w-7 place-items-center rounded-md border border-line-strong text-dim transition-colors hover:bg-hover hover:text-text"><ImagePlus size={15} aria-hidden /></button>
              <input ref={picker} type="file" multiple hidden onChange={(e) => { addFiles(e.target.files); e.target.value = '' }} />
              <span className="flex-1" />
              <span className={`text-xs text-dim${tight ? ' sr-only' : ''}`}>{t(working ? 'terminals.chat.view.enterSendsEscStops' : 'terminals.chat.view.enterSends', { who })}</span>
              <button onClick={() => submit()} disabled={!draft.trim()}
                className="flex h-7 items-center gap-1 rounded-lg bg-accent px-3 text-sm font-semibold text-on-accent transition-transform hover:bg-accent-hover active:scale-95 disabled:opacity-40">{t('terminals.chat.view.send')}<ArrowUp size={14} /></button>
            </div>
            )}
          </div>
        </div>
      </div>
    </div>
    </Opened.Provider>
    </Back.Provider>
    </View.Provider>
    </Folder.Provider>
    </Where.Provider>
    </Over.Provider>
    </Phone.Provider>
    </Open.Provider>
    </Who.Provider>
    </Find.Provider>
  )
}
