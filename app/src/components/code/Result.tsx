import type { Extension } from '@codemirror/state'
import { MessagesSquare } from 'lucide-react'
import { useEffect } from 'react'

import { t } from '../../i18n'
import { cancelAsk, isRunning, loadResult, markSeen, useAsks } from './ask'
import { SECONDARY } from './buttons'
import { MarkdownView } from '../markdown/MarkdownView'
import type { AskResult } from '../../types/code'
import { ProposedFileView } from './ProposedFile'

type Props = {
  askId: string
  languageFor?: (path: string) => Extension[]  // the editor's language for a path (stable per path)
  onKeepTalking?: (cluster: string, chatId: string, agent: string) => void
  onOpenFile?: (cluster: string, path: string) => void  // after saving, show the file
}

/** An ask's outcome: the agent's answer, then a diff for each file it wants to change. */
export function Result({ askId, languageFor, onKeepTalking, onOpenFile }: Props) {
  const { asks } = useAsks()
  const ask = asks.find((a) => a.status.id === askId)

  useEffect(() => {
    if (ask && !isRunning(ask)) {
      markSeen(askId)
      if (ask.status.state !== 'failed' && !ask.result) void loadResult(askId)
    }
  }, [askId, ask?.status.state])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!ask) return <p className="text-sm text-dim">{t('code.result.gone')}</p>

  if (isRunning(ask)) {
    return (
      <div className="flex flex-col items-start gap-3">
        <p className="text-base">{ask.status.detail || t('code.result.working')}</p>
        <p className="text-sm text-dim">{t('code.result.keepsGoing')}</p>
        {ask.error && <p className="text-sm text-bad">{ask.error}</p>}
        <button type="button" className={SECONDARY} onClick={() => void cancelAsk(askId)}>{t('code.result.stop')}</button>
      </div>
    )
  }

  if (ask.status.state === 'cancelled') return <Stopped result={ask.result} />

  if (ask.status.state !== 'done') {
    return (
      <p className="text-base text-dim">
        {ask.status.detail || t('code.result.couldNotFinish')}
      </p>
    )
  }

  const result = ask.result
  if (!result) return <p className="text-sm text-dim">{ask.error || t('code.result.getting')}</p>

  return (
    <div className="flex flex-col gap-5">
      {result.answer.trim() && <MarkdownView text={result.answer} look="chat" />}
      {result.files.map((f) => (
        <ProposedFileView key={f.path} cluster={ask.cluster} file={f} agent={ask.status.agent}
          languageFor={languageFor} onOpenFile={onOpenFile} />
      ))}
      {result.files.length === 0 && !result.answer.trim() && <p className="text-base text-dim">{t('code.result.noAnswer')}</p>}
      {result.chat_id && onKeepTalking && (
        <button type="button" className={`${SECONDARY} self-start`}
          onClick={() => onKeepTalking(ask.cluster, result.chat_id, ask.status.agent)}>
          <MessagesSquare size={16} /> {t('code.result.keepTalking')}
        </button>
      )}
    </div>
  )
}

/** An ask you stopped: which files were put back, which weren't, and where the copies are. */
function Stopped({ result }: { result: AskResult | null }) {
  const lists = [[t('code.result.putBack'), result?.put_back ?? []], [t('code.result.leftAsIs'), result?.left ?? []]] as const
  return (
    <div className="flex flex-col gap-3">
      <p className="text-base text-dim">{t('code.result.youStopped')}</p>
      {lists.map(([title, names]) => names.length > 0 && (
        <div key={title} className="text-sm">
          <p>{title}</p>
          <ul className="list-disc pl-5">{names.map((n) => <li key={n} className="break-all">{n}</li>)}</ul>
        </div>
      ))}
      {result?.notes.map((n) => <p key={n} className="text-sm">{n}</p>)}
      {lists.some(([, names]) => names.length > 0)
        && <p className="text-sm text-dim">{t('code.result.copies', { folder: result?.folder ?? '' })}</p>}
    </div>
  )
}
