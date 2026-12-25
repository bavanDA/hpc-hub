import { CircleAlert, GitBranch, RefreshCw } from 'lucide-react'
import { useState } from 'react'

import { useActiveCluster } from '../components/clusters/active'
import { ClustersWait } from '../components/clusters/ClustersWait'
import { shortName } from '../components/clusters/loginCopy'
import { NotConnected } from '../components/clusters/NotConnected'
import { Confirm } from '../components/e/Confirm'
import { EButton } from '../components/e/EButton'
import { EmptyState } from '../components/e/EmptyState'
import { EPage } from '../components/e/EPage'
import { IconBtn } from '../components/e/IconBtn'
import { AddSkillsDialog } from '../components/skills/AddSkillsDialog'
import { AddToDialog } from '../components/skills/AddTo'
import { SkillSections } from '../components/skills/SkillSections'
import { useSkills } from '../components/skills/useSkills'
import { Spinner } from '../components/ui/Spinner'
import { useToast } from '../components/useToast'
import { t } from '../i18n'
import { call } from '../rpc'
import type { CatalogSkill, Skill } from '../types/skills'

export function Skills() {
  const toast = useToast()
  const { clusters, cluster: active, session, connected, error: clustersError } = useActiveCluster()
  const cluster = active?.id ?? ''
  const { list, error, loading, load } = useSkills(cluster, connected)
  const [adding, setAdding] = useState('')  // the catalog skill being added
  const [choosing, setChoosing] = useState<CatalogSkill | null>(null)
  const [dialog, setDialog] = useState(false)
  const [removing, setRemoving] = useState<Skill | null>(null)
  const label = (id: string) => list?.targets.find((t) => t.id === id)?.label ?? id

  const addOwn = (folder: string, skill: string, targets: string[]) => {
    setAdding(folder)
    call('skills.add', { cluster, folder, targets })
      .then(() => { toast(t('app.skillsPage.added', { skill, targets: targets.map(label).join(', ') })); load() })
      .catch((e: Error) => toast(t('app.skillsPage.couldNotAdd', { skill, error: e.message })))
      .finally(() => setAdding(''))
  }
  const remove = (k: Skill) => {
    setRemoving(null)
    call('skills.remove', { cluster, path: k.path, target: k.target })
      .then(() => { toast(t('app.skillsPage.removed', { name: k.name })); load() })
      .catch((e: Error) => toast(t('app.skillsPage.couldNotRemove', { name: k.name, error: e.message })))
  }

  let body
  if (!active && !error) body = <ClustersWait clusters={clusters} error={clustersError} className="h-64" />
  else if (active && (!connected || error.startsWith('Connect to'))) body = <div className="h-[60vh]"><NotConnected
    cluster={active} session={session} what={t('app.skillsPage.what')} /></div>
  else if (!list && !error) body = <div className="grid h-64 place-items-center"><Spinner size={24} /></div>
  else if (error || !list) body = <EmptyState icon={CircleAlert} title={t('app.skillsPage.couldNotRead')} text={error} report />
  else body = <SkillSections list={list} adding={adding} label={label} onAdd={setChoosing} onRemove={setRemoving} />

  return (
    <EPage actions={connected && <>
      {loading && list && <Spinner />}
      <IconBtn icon={RefreshCw} label={t('common.refresh')} onClick={load} />
      <EButton kind="primary" icon={GitBranch} disabled={!list} onClick={() => setDialog(true)}>
        {t('app.skillsPage.addFromGit')}</EButton>
    </>}>
      <div className="-mt-5">{body}</div>
      {choosing && list && <AddToDialog skill={choosing} targets={list.targets} onClose={() => setChoosing(null)}
        onAdd={(t) => addOwn(choosing.folder, choosing.name, t)} />}
      {dialog && list && <AddSkillsDialog cluster={cluster} name={shortName(list)} targets={list.targets}
        repo={list.default_repo} onClose={() => setDialog(false)} onDone={load} />}
      {removing && (
        <Confirm title={t('app.skillsPage.removeAsk', { name: removing.name })} keep={t('app.e.keepIt')}
          act={t('common.remove')} onClose={() => setRemoving(null)}
          onAct={() => remove(removing)}>
          <p>{t('app.skillsPage.removeText', { agent: label(removing.target), cluster: list ? shortName(list) : '' })}</p>
        </Confirm>
      )}
    </EPage>
  )
}
