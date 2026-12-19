// Slurm's states for a job still in the queue (squeue's JOB STATE CODES): one list for every page, so the terminal
// bar and the job watch agree on whether a job ended. 2026-12-19: the bar read CONFIGURING as ended.
export const WAITING = new Set(['PENDING', 'REQUEUED', 'REQUEUE_FED', 'REQUEUE_HOLD', 'RESV_DEL_HOLD', 'SPECIAL_EXIT'])
// it has its nodes: starting on them (CONFIGURING), running, paused, or finishing
export const ON_NODES = new Set(['RUNNING', 'CONFIGURING', 'COMPLETING', 'SUSPENDED', 'STOPPED', 'RESIZING',
  'SIGNALING', 'STAGE_OUT'])
export const LIVE = new Set([...WAITING, ...ON_NODES])
