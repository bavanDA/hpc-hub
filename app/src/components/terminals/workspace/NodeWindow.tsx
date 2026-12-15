import type { Cluster } from '../../../types/clusters'
import { ComputeDialog } from '../../clusters/ComputeDialog'
import { BringBackScope } from './BringBack'
import { closeNodeWindow, useNodeWindow } from './askNode'

/** The real Get a node window with Bring back in it. also: the dead tab that opened it; fresh: ask for a new node
 *  even when the cluster already has one. */
export function NodeWindow({ cluster, also = '', fresh = false, onClose }:
  { cluster: Cluster; also?: string; fresh?: boolean; onClose: () => void }) {
  return (
    <BringBackScope cluster={cluster.id} also={also} fresh={fresh}>
      <ComputeDialog cluster={cluster} onClose={onClose} fresh={fresh} />
    </BringBackScope>
  )
}

/** The window a dead tab's Continue opened (nodeWindow.ts), on the Terminals page. */
export function NodeWindowHost() {
  const w = useNodeWindow()
  return w && <NodeWindow key={`${w.cluster.id}:${w.also}:${w.fresh ? '1' : '0'}`}
    cluster={w.cluster} also={w.also} fresh={w.fresh} onClose={closeNodeWindow} />
}
