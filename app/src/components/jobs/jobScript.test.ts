import { describe, expect, it } from 'vitest'

import {
  buildJobScript, buildSbatchHeader, formatWalltime, isValidScriptName, joinRemotePath, parseWalltime, syncScriptHeader,
  type JobSpec,
} from './jobScript'

const base = (over: Partial<JobSpec> = {}): JobSpec => ({
  jobName: 'train',
  account: 'mygroup',
  qos: 'standard',
  partition: 'general',
  hours: 2,
  minutes: 30,
  cpus: 4,
  memGb: 16,
  nodes: 1,
  gpus: 0,
  gpuType: '',
  output: '%x.%j.out',
  error: '%x.%j.err',
  mailUser: '',
  mailType: 'END,FAIL',
  extra: '',
  ...over,
})

describe('walltime conversion', () => {
  it('formats hours and minutes as Slurm walltime', () => {
    expect(formatWalltime(1, 0)).toBe('01:00:00')
    expect(formatWalltime(2, 30)).toBe('02:30:00')
    expect(formatWalltime(36, 15)).toBe('1-12:15:00')
    expect(formatWalltime(0, 0)).toBe('00:01:00')
  })
  it('parses Slurm walltimes back to hours and minutes', () => {
    expect(parseWalltime('04:00:00')).toEqual({ hours: 4, minutes: 0 })
    expect(parseWalltime('1-12:30:00')).toEqual({ hours: 36, minutes: 30 })
    expect(parseWalltime('45')).toEqual({ hours: 0, minutes: 45 })
    expect(parseWalltime('bad')).toEqual({ hours: 1, minutes: 0 })
  })
})

describe('buildSbatchHeader and buildJobScript', () => {
  it('generates clean #SBATCH directives including GPUs, mail, and extra lines', () => {
    const lines = buildSbatchHeader(base({
      gpus: 2,
      gpuType: 'a100',
      nodes: 2,
      mailUser: 'alice@example.edu',
      extra: '--constraint=intel\n#SBATCH --exclusive',
    }))
    expect(lines).toEqual([
      '#!/bin/bash',
      '#SBATCH --job-name=train',
      '#SBATCH --account=mygroup',
      '#SBATCH --qos=standard',
      '#SBATCH --partition=general',
      '#SBATCH --nodes=2',
      '#SBATCH --ntasks=1',
      '#SBATCH --cpus-per-task=4',
      '#SBATCH --mem=16G',
      '#SBATCH --time=02:30:00',
      '#SBATCH --gres=gpu:a100:2',
      '#SBATCH --output=%x.%j.out',
      '#SBATCH --error=%x.%j.err',
      '#SBATCH --mail-user=alice@example.edu',
      '#SBATCH --mail-type=END,FAIL',
      '#SBATCH --constraint=intel',
      '#SBATCH --exclusive',
    ])
  })

  it('quotes arguments with spaces and omits blank optional fields', () => {
    const lines = buildSbatchHeader(base({ jobName: 'my job', account: '', qos: '', partition: '', output: '', error: '' }))
    expect(lines).toContain('#SBATCH "--job-name=my job"')
    expect(lines.some((l) => l.includes('--account='))).toBe(false)
    expect(lines.some((l) => l.includes('--partition='))).toBe(false)
  })
})

describe('syncScriptHeader', () => {
  it('updates #SBATCH directives while preserving user commands below', () => {
    const initial = buildJobScript(base({ cpus: 4 }), 'module load python/3.11\npython train.py --epochs 10\n')
    const updated = syncScriptHeader(initial, base({ cpus: 8, memGb: 64, gpus: 1 }))
    expect(updated).toContain('#SBATCH --cpus-per-task=8')
    expect(updated).toContain('#SBATCH --mem=64G')
    expect(updated).toContain('#SBATCH --gres=gpu:1')
    expect(updated).toContain('module load python/3.11\npython train.py --epochs 10\n')
  })
})

describe('script name and path helpers', () => {
  it('validates script names without path separators', () => {
    expect(isValidScriptName('job.sh')).toBe(true)
    expect(isValidScriptName('train_v2.slurm')).toBe(true)
    expect(isValidScriptName('')).toBe(false)
    expect(isValidScriptName('../evil.sh')).toBe(false)
    expect(isValidScriptName('dir/job.sh')).toBe(false)
    expect(isValidScriptName('..')).toBe(false)
  })

  it('joins remote folder and filename cleanly', () => {
    expect(joinRemotePath('~/', 'job.sh')).toBe('~/job.sh')
    expect(joinRemotePath('/scratch/alice', 'run.sbatch')).toBe('/scratch/alice/run.sbatch')
    expect(joinRemotePath('/', 'job.sh')).toBe('/job.sh')
  })
})
