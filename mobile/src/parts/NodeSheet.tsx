// A cluster's compute node on the phone: the desktop's size rows (NodeFields) and its Get a node window, with the
// phone's Queue and priority window, which answers Android's Back.
import type { ComponentProps } from 'react'

import { ComputeDialog } from '@shared/components/clusters/ComputeDialog'
import { BringBackScope } from '@shared/components/terminals/workspace/BringBack'
import { closeNodeWindow, useNodeWindow } from '@shared/components/terminals/workspace/askNode'
import { NodeFields as DesktopNodeFields } from '@shared/components/clusters/node/NodeFields'
import { QueueWindow } from '@shared/components/clusters/node/QueueDialog'
import type { Cluster } from '@shared/types/clusters'
import { BackLayer } from '../ui'
import { QueueDialog } from './clusters/QueueDialog'

/** The size rows: quick sizes, then cores, memory, time, the queue, and the cost. A wrapper so pages keep passing
 *  the cluster itself. */
export function NodeFields({ cluster, ...props }:
  { cluster: Cluster } & Omit<ComponentProps<typeof DesktopNodeFields>, 'cluster'>) {
  return <QueueWindow.Provider value={QueueDialog}>
    <DesktopNodeFields cluster={cluster.id} {...props} /></QueueWindow.Provider>
}

/** Get a node now: the desktop's window, the saved size filled in; asks about maintenance first. Bring back lists the
 *  sessions that died with the last node (also: the dead tab whose Continue opened it). */
export function NodeSheet({ cluster, also = '', fresh = false, onClose }:
  { cluster: Cluster; also?: string; fresh?: boolean; onClose: () => void }) {
  return (
    <BackLayer onBack={onClose}><QueueWindow.Provider value={QueueDialog}>
      <BringBackScope cluster={cluster.id} also={also} fresh={fresh}>
        <ComputeDialog cluster={cluster} onClose={onClose} fresh={fresh} /></BringBackScope></QueueWindow.Provider></BackLayer>
  )
}

/** The window a dead chat's Continue opened, set to the size of the job that ended. */
export function NodeWindowHost() {
  const w = useNodeWindow()
  return w && <NodeSheet key={`${w.cluster.id}:${w.also}:${w.fresh ? '1' : '0'}`}
    cluster={w.cluster} also={w.also} fresh={w.fresh} onClose={closeNodeWindow} />
}
