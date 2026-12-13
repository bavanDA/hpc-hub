// Change a cluster's SU cap in a running run (multirun.cap).
import { call } from '../../rpc'

/** A run, as the board reads it (multirun.status). */
export type RunWhere = { cluster: string; folder: string; run: string }

/** The cap of cid in the run at where: whole SU, null for none. */
export const setCap = (where: RunWhere, cid: string, cap: number | null) => call('multirun.cap', { ...where, cid, cap })
