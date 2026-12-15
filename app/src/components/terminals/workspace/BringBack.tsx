// "Bring back" in the real Get a node window (the owner's mockup sessions-continue.html): under the size, the
// sessions that died with your last node, each ticked; an agent's line says it resumes its chat and the message it
// gets (Edit changes it), a shell's that it opens again in its folder. When the job's size differs from the window's,
// "Use that size" sets it. Get node brings the ticked ones back once the node is there (run.ts).
//
// The window (clusters/ComputeDialog.tsx) is opened inside <BringBackScope>; its size rows (NodeFields) show
// <BringBackSlot>, which is nothing outside a scope (an agent's window, Settings).
import { Check, Info } from 'lucide-react'
import { createContext, useCallback, useContext, useEffect, useRef, useState, type Dispatch, type ReactNode,
  type SetStateAction } from 'react'

import { t } from '../../../i18n'
import type { Profile } from '../../../types/clusters'
import { clusterSnapshot } from '../../clusters/store'
import { human, minutes } from '../../clusters/time'
import { AGENT_NAMES } from '../../../types/terminals'
import { noted } from '../../report/recent'
import { SessionIcon } from '../SessionIcon'
import { folderText } from '../sessionText'
import { chatOf, chosen, endedSize, lastNode, sizeDiffers, updateDraft, type Draft } from './picks'
import { afterWindow } from './run'
import { readSpace, useStore } from './store'
import { EMPTY } from './types'
import { clock } from './words'

type Scope = { cluster: string; also: string; draft: Draft; setDraft: Dispatch<SetStateAction<Draft>>
  onShown: () => void }

const BringBackContext = createContext<Scope | null>(null)

/** Around the Get a node window: what Bring back lists and what you ticked. also: the dead tab that opened it. When
 *  the window closes after Get node, the ticked sessions come back on the node. */
export function BringBackScope({ cluster, also = '', fresh = false, children }:
  { cluster: string; also?: string; fresh?: boolean; children: ReactNode }) {
  const space = useStore().spaces[cluster] ?? EMPTY
  // what you changed (unticked, a message written); the list itself follows what the cluster keeps
  const [mine, setDraft] = useState<Draft>({ ids: [], picks: {}, messages: {} })
  const draft = updateDraft(mine, space, also)
  const shown = useRef(false)  // the list was on screen: only then does closing bring anything back
  const alive = useRef(false)
  const latest = useRef({ draft, space })
  const onShown = useCallback(() => { shown.current = true }, [])
  useEffect(() => { latest.current = { draft, space } })
  // looked at again: what died just now too
  useEffect(() => { readSpace(cluster).catch(noted('Could not read the workspace')) }, [cluster])
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      // a moment later: React's development mode takes a window down and up again once, which isn't a close
      setTimeout(() => {
        const { draft: d, space: w } = latest.current
        const from = (fresh ? clusterSnapshot().sessions[cluster]?.job : '') || lastNode(w).job
        if (!alive.current && shown.current) afterWindow(cluster, chosen(d), from)
      }, 0)
    }
  }, [cluster, fresh])
  return <BringBackContext.Provider value={{ cluster, also, draft, setDraft, onShown }}>{children}</BringBackContext.Provider>
}

/** In NodeFields, for a request now: the Bring back part when the window was opened in a scope for this cluster. */
export function BringBackSlot({ cluster, value, onChange }: { cluster: string; value: Profile
  onChange: (p: Profile) => void }) {
  const scope = useContext(BringBackContext)
  if (!scope || scope.cluster !== cluster || !scope.draft.ids.length) return null
  return <BringBackPart scope={scope} value={value} onChange={onChange} />
}

function BringBackPart({ scope, value, onChange }: { scope: Scope; value: Profile; onChange: (p: Profile) => void }) {
  const space = useStore().spaces[scope.cluster] ?? EMPTY
  const [editing, setEditing] = useState('')
  const { draft, setDraft, onShown } = scope
  useEffect(onShown, [onShown])
  const last = lastNode(space)
  const job = space.jobs[last.job] ?? {}
  const time = clock(last.end)
  const mins = job.time ? minutes(job.time) : null
  const flip = (id: string) => setDraft((d) => ({ ...d, picks: { ...d.picks, [id]: !(d.picks[id] ?? true) } }))
  const write = (id: string, text: string) => setDraft((d) => ({ ...d, messages: { ...d.messages, [id]: text } }))

  return (
    <section className="pt-5 pb-4">
      <h3 className="px-5 pb-1.5 text-xs font-semibold tracking-wide text-dim uppercase">
        {t('clusters.node.bringBack.title')}</h3>
      <div className="border-t border-line">
        {draft.ids.map((id) => {
          const k = space.tabs.find((x) => x.session === id)
          const on = !!draft.picks[id]
          const agent = chatOf(id)
          const folder = folderText(k?.folder ?? '', [], 40) || '~'
          const message = draft.messages[id] ?? ''
          const sub = !agent ? t('clusters.node.bringBack.opensAgain', { folder })
            : message.trim() ? t('clusters.node.bringBack.resumes', { folder, message })
            : t('clusters.node.bringBack.resumesQuiet', { folder })
          return (
            <div key={id}>
              <div role="checkbox" aria-checked={on} tabIndex={0} onClick={() => flip(id)}
                onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(id) } }}
                className="flex min-h-12 w-full cursor-pointer items-start gap-3 border-b border-line py-2.5 pr-3 pl-5
                  text-left hover:bg-hover active:bg-pressed">
                <span className={`mt-px grid size-5 shrink-0 place-items-center rounded-[5px] border-[1.5px] ${on
                  ? 'border-accent bg-accent text-on-accent' : 'border-line-strong'}`}>
                  {on && <Check size={14} strokeWidth={3} />}</span>
                <span className={`min-w-0 flex-1 ${on ? '' : 'opacity-50'}`}>
                  <span className="flex items-center gap-2 break-words"><SessionIcon session={id} />{k?.title ?? id}</span>
                  <span className="mt-0.5 block text-sm break-words text-dim">{sub}</span>
                </span>
                {agent && on && (
                  <button type="button" onClick={(e) => { e.stopPropagation(); setEditing(editing === id ? '' : id) }}
                    className="rounded-md px-2 py-1 text-sm font-semibold hover:bg-hover">
                    {editing === id ? t('common.done') : t('common.edit')}</button>
                )}
              </div>
              {agent && on && editing === id && (
                <label className="flex flex-col gap-2 border-b border-line bg-control px-5 pt-2.5 pb-3">
                  <span className="text-sm text-dim">
                    {t('clusters.node.bringBack.messageTo', { agent: AGENT_NAMES[agent] })}</span>
                  <input autoFocus value={message} onChange={(e) => write(id, e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); setEditing('') } }}
                    className="h-11 rounded-lg border border-line-strong bg-window px-3 font-mono text-sm outline-none
                      focus:border-accent focus:ring-1 focus:ring-accent" />
                </label>
              )}
            </div>
          )
        })}
      </div>
      <p className="px-5 pt-2 text-sm text-dim">{last.node && time
        ? t('clusters.node.bringBack.note', { node: last.node, time })
        : t('clusters.node.bringBack.noteNoNode')}</p>
      {sizeDiffers(value, job) && (
        <p className="flex items-start gap-2 px-5 pt-2.5 text-sm text-dim">
          <Info size={16} className="mt-px shrink-0" />
          <span>{job.gpus
            ? t('clusters.node.bringBack.hadGpus', { job: last.job, cpus: job.cpus ?? 0, gpus: job.gpus,
              gb: job.mem_gb ?? 0, time: mins ? human(mins) : '' })
            : t('clusters.node.bringBack.had', { job: last.job, cpus: job.cpus ?? 0, gb: job.mem_gb ?? 0,
              time: mins ? human(mins) : '' })}{' '}
            <button type="button" onClick={() => onChange(endedSize(job, value))}
              className="font-semibold text-text underline underline-offset-2">
              {t('clusters.node.bringBack.useSize')}</button></span>
        </p>
      )}
    </section>
  )
}
