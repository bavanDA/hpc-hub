import { useEffect, useState } from 'react'

import { call } from '../../rpc'
import type { AgentModel } from '../chat/agentModels'
import type { AgentOption } from '../../types/tools'
import { liveModelsMethod, mergeModelChoices } from './liveModels'

/** Fetch live model choices for agents that expose a cluster CLI list (Antigravity, Cursor), falling back to catalog choices. */
export function useLiveAgentOptions<T extends AgentOption>(
  cluster: string,
  agentId: string,
  baseOptions: T[],
  currentModel = '',
): T[] {
  const [live, setLive] = useState<AgentModel[]>([])
  const method = liveModelsMethod(agentId)

  useEffect(() => {
    setLive([])
    if (!cluster || !method) return
    let gone = false
    call<AgentModel[]>(method, { cluster })
      .then((models) => { if (!gone && Array.isArray(models) && models.length) setLive(models) })
      .catch(() => {})  // quiet: built-in catalog fallback choices are already shown
    return () => { gone = true }
  }, [cluster, method])

  return mergeModelChoices(baseOptions, live, currentModel)
}
