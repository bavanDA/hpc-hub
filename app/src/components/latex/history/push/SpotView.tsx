import { useEffect, useState } from 'react'

import { t } from '../../../../i18n'
import type { Pick, Spot } from '../../../../types/history'
import { Avatar } from '../ui/Avatar'
import { Segments } from '../ui/Segments'
import { CodeLine } from './CodeLine'
import { pickLabel } from './picks'

export function SpotView({ spot, theirs, pick, onPick }:
  { spot: Spot; theirs: string; pick: Pick | undefined; onPick: (p: Pick) => void }) {
  const [text, setText] = useState(spot.mine.join('\n'))
  useEffect(() => setText(spot.mine.join('\n')), [spot])
  const result = !pick || spot.whole ? null : pick.take === 'mine' ? spot.mine : pick.take === 'theirs' ? spot.theirs
    : pick.take === 'both' ? [...spot.mine, ...spot.theirs] : (pick.text ?? '').split('\n')
  const about = (who: 'mine' | 'theirs') => {  // a file settled as a whole, when there are no lines to show
    const f = spot.whole?.[who]
    return !f || f.is === 'text' ? '' : f.is === 'link' ? t('latex.history.spotView.link')
      : f.is === 'binary' ? t('latex.history.spotView.notText', { kb: Math.max(1, Math.round(f.size / 1024)) })
        : who === 'mine' ? t('latex.history.spotView.youDeleted') : t('latex.history.spotView.theyDeleted', { theirs })
  }
  const side = (who: 'mine' | 'theirs') => {
    const rows = spot[who], c = who === 'mine' ? spot.mine_commit : spot.theirs_commit
    const on = pick?.take === who
    return (
      <button onClick={() => onPick({ take: who })}
        className={`min-w-0 flex-1 overflow-hidden rounded-xl border text-left ${on ? 'border-text ring-1 ring-text'
          : 'border-line-strong hover:bg-hover'}`}>
        <div className="flex h-10 items-center gap-2 border-b border-line px-3 text-sm">
          <Avatar name={who === 'mine' ? (c?.author ?? 'you') : theirs} size={20} />
          <span className="font-semibold">
            {who === 'mine' ? t('latex.history.spotView.yours') : t('latex.history.spotView.theirs', { theirs })}</span>
          <span className="min-w-0 flex-1 truncate text-dim">{c?.subject ?? ''}</span>
          <span className={`grid size-[18px] place-items-center rounded-full border-2 ${on ? 'border-text' : 'border-line-strong'}`}>
            {on && <span className="size-2 rounded-full bg-text" />}</span>
        </div>
        {about(who) ? <p className="px-3 py-2 text-sm">{about(who)}</p>
          : <div className="max-h-[420px] overflow-y-auto py-1 font-mono text-[13px] leading-[19px]">
          {spot.before.map((t, i) => <CodeLine key={`b${i}`} n={spot.line - spot.before.length + i} t={t} />)}
          {rows.map((t, i) => <CodeLine key={i} n={spot.line + i} t={t} changed />)}
          {spot.after.slice(0, 1).map((t, i) => <CodeLine key={`a${i}`} n={spot.line + rows.length + i} t={t} />)}
        </div>}
      </button>
    )
  }
  return (
    <>
      <div className="mt-3 flex gap-3">{side('mine')}{side('theirs')}</div>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Segments value={pick?.take ?? ('' as Pick['take'])} onChange={(take) => onPick(take === 'edit'
          ? { take, text } : { take })} options={(spot.whole ? ['mine', 'theirs'] as const : ['mine', 'theirs', 'both', 'edit'] as const)
          .map((k): [Pick['take'], string] => [k, pickLabel(k, theirs)])} />
        <span className="flex-1" />
        <span className="text-sm text-dim">{spot.whole ? t('latex.history.spotView.wholeTip') : t('latex.history.spotView.tip', { theirs })}</span>
      </div>
      {pick?.take === 'edit' ? (
        <textarea value={text} onChange={(e) => { setText(e.target.value); onPick({ take: 'edit', text: e.target.value }) }}
          rows={Math.max(3, text.split('\n').length + 1)} aria-label={t('latex.history.spotView.linesLabel')}
          className="mt-4 w-full max-w-[880px] rounded-lg border border-line-strong bg-view p-2 font-mono text-[13px]
            outline-none focus:border-accent" />
      ) : result && (
        <div className="mt-4 max-w-[880px]">
          <div className="mb-1 text-xs font-semibold tracking-wide text-dim uppercase">
            {result.length === 1 ? t('latex.history.spotView.lineWillRead', { line: spot.line })
              : t('latex.history.spotView.linesWillRead', { from: spot.line, to: spot.line + result.length - 1 })}</div>
          <div className="rounded-lg border border-line-strong py-1 font-mono text-[13px] leading-[19px]">
            {result.map((t, i) => <CodeLine key={i} n={spot.line + i} t={t} />)}</div>
        </div>
      )}
      {spot.theirs_commit && <p className="mt-2 text-xs text-dim">
        {t('latex.history.spotView.cameWith', { theirs, subject: spot.theirs_commit.subject })}</p>}
    </>
  )
}
