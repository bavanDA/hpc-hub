import { Plus } from 'lucide-react'
import { useEffect } from 'react'

import { t } from '../i18n'
import { ClusterCard } from '../components/ClusterCard'
import { AddServerDialog } from '../components/clusters/addServer/AddServerDialog'
import { openDraft, useDraft } from '../components/clusters/addServer/draft'
import { load, useClusters } from '../components/clusters/store'
import { EButton } from '../components/e/EButton'
import { Spinner } from '../components/ui/Spinner'

export function Clusters() {
  const { clusters, sessions, logs, error } = useClusters()
  const adding = useDraft().open  // still open after the Terminal tab: the window comes back as it was
  useEffect(load, [])

  if (error) return <p className="p-8 text-bad">{t('clusters.page.loadFailed', { error })}</p>
  if (!clusters) return <div className="grid h-full place-items-center"><Spinner size={40} /></div>
  const session = (id: string) => sessions[id] ?? { id, state: 'Disconnected' as const }
  // one main button on the page: Connect on the first cluster that isn't connected
  const first = clusters.find((c) => ['Disconnected', 'Error'].includes(session(c.id).state))?.id
  return (
    <div className="mx-auto flex max-w-[700px] flex-col gap-[18px] px-4 py-6">
      {clusters.map((c) => (
        <ClusterCard key={c.id} cluster={c} session={session(c.id)} log={logs[c.id] ?? []} primary={c.id === first} />
      ))}
      <div><EButton icon={Plus} onClick={openDraft}>{t('clusters.addServer.open')}</EButton></div>
      {adding && <AddServerDialog />}
    </div>
  )
}
