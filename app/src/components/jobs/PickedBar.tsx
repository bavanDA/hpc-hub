import { t, tn } from '../../i18n'
import type { Job } from '../../types/jobs'
import { Button } from '../ui/Button'
import { once } from './tasks'

export function PickedBar({ chosen, onClear, onCancel }: { chosen: Job[]; onClear: () => void; onCancel: () => void }) {
  const n = once(chosen).rows.length  // as the question counts them
  return (
    <div className="flex shrink-0 items-center gap-3 border-y border-line px-4 py-2">
      <span className="flex-1 font-medium">{tn('clusters.jobs.picked.count', n)}</span>
      <Button onClick={onClear}>{t('clusters.jobs.picked.clear')}</Button>
      <Button kind="danger-solid" onClick={onCancel}>{tn('clusters.jobs.picked.cancel', n)}</Button>
    </div>
  )
}
