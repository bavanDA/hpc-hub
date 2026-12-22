import { describe, expect, it } from 'vitest'

import { setDirective, withFix } from './sbatchEdit'

const SCRIPT = '#!/bin/bash\n#SBATCH --job-name=train\n#SBATCH --mem=256G\n#SBATCH -c 16\n\npython train.py\n'

describe('setDirective', () => {
  it('changes the line that sets it', () => {
    expect(setDirective(SCRIPT, 'mem', '46G')).toBe(SCRIPT.replace('--mem=256G', '--mem=46G'))
    expect(setDirective(SCRIPT, 'cpus-per-task', '3')).toBe(SCRIPT.replace('-c 16', '--cpus-per-task=3'))
  })

  it('replaces memory per core with memory for the job', () => {
    const per = '#!/bin/bash\n#SBATCH --mem-per-cpu=16G\n#SBATCH --mem-per-cpu 8G\npython x.py\n'
    expect(setDirective(per, 'mem', '8G', ['mem-per-cpu'])).toBe('#!/bin/bash\n#SBATCH --mem=8G\npython x.py\n')
  })

  it('adds a line after the last #SBATCH line, or after #!', () => {
    expect(setDirective('#!/bin/bash\n#SBATCH -t 1:00:00\npython x.py\n', 'mem', '8G'))
      .toBe('#!/bin/bash\n#SBATCH -t 1:00:00\n#SBATCH --mem=8G\npython x.py\n')
    expect(setDirective('#!/bin/bash\npython x.py\n', 'mem', '8G')).toBe('#!/bin/bash\n#SBATCH --mem=8G\npython x.py\n')
    expect(setDirective('python x.py', 'mem', '8G')).toBe('#SBATCH --mem=8G\npython x.py')
  })

  it('puts in the fix hpchub-size offers', () => {
    expect(withFix(SCRIPT, { mem_gb: 46 })).toBe(SCRIPT.replace('--mem=256G', '--mem=46G'))
    expect(withFix(SCRIPT, { cpus: 3 })).toBe(SCRIPT.replace('-c 16', '--cpus-per-task=3'))
  })

  it.each([
    ['--mem=100G --time=10:00:00', '--mem=8G --time=10:00:00'],
    ['--time=10:00:00 --mem 100G -p gpu', '--time=10:00:00 --mem=8G -p gpu'],
    ['-J "my run" --mem=100G  # big', '-J "my run" --mem=8G  # big'],
    ['--mem-per-cpu=4G -N 1 --mem=100G', '--mem=8G -N 1'],
    ['--exclusive --mem=100G -t 5', '--exclusive --mem=8G -t 5'],
    ['--mem="100G" --time=5', '--mem=8G --time=5'],
  ])('keeps the other options of the line: %s', (before, after) => {
    const script = (line: string) => `#!/bin/bash\n#SBATCH ${line}\n\npython train.py\n`
    expect(setDirective(script(before), 'mem', '8G', ['mem-per-cpu'])).toBe(script(after))
  })

  it('keeps the other options with cores too, written -c 16 or -c16', () => {
    for (const c of ['-c 16', '-c16', '--cpus-per-task 16', '--cpus-per-task=16'])
      expect(setDirective(`#SBATCH -n 1 ${c} -t 5\n`, 'cpus-per-task', '3')).toBe('#SBATCH -n 1 --cpus-per-task=3 -t 5\n')
  })

  it.each([
    ['-Hc8 -t 5', '-H --cpus-per-task=3 -t 5'],
    ['-Hc 8 -t 5', '-H --cpus-per-task=3 -t 5'],
    ['-HOc"8" -t 5', '-HO --cpus-per-task=3 -t 5'],
    ['--cpus-per-t=8 -t 5', '--cpus-per-task=3 -t 5'],
    ['--cpus-per-t 8 -t 5', '--cpus-per-task=3 -t 5'],
    ['--share --cpus-per-task=8', '--share --cpus-per-task=3'],
    ['--stepmgr -c 8', '--stepmgr --cpus-per-task=3'],
    ['--exclus -c 8', '--exclus --cpus-per-task=3'],
    ['-c 8 -Hc9 -t 5', '--cpus-per-task=3 -H -t 5'],
  ])('knows options written short or together: %s', (before, after) => {
    expect(setDirective(`#SBATCH ${before}\nrun\n`, 'cpus-per-task', '3')).toBe(`#SBATCH ${after}\nrun\n`)
  })

  it('knows memory per core by its first letters, and leaves memory per GPU', () => {
    expect(setDirective('#SBATCH --mem-per-c=4G\nrun\n', 'mem', '8G', ['mem-per-cpu'])).toBe('#SBATCH --mem=8G\nrun\n')
    expect(setDirective('#SBATCH --mem-per-g=4G\nrun\n', 'mem', '8G', ['mem-per-cpu']))
      .toBe('#SBATCH --mem-per-g=4G\n#SBATCH --mem=8G\nrun\n')
  })

  it('leaves a c that belongs to another option', () => {
    for (const line of ['#SBATCH -Jc8', '#SBATCH -HJ c8', '#SBATCH -khc8'])
      expect(setDirective(`${line}\nrun\n`, 'cpus-per-task', '3')).toBe(`${line}\n#SBATCH --cpus-per-task=3\nrun\n`)
  })

  it('takes later ones away and keeps what stands beside them', () => {
    expect(setDirective('#SBATCH --mem=9G\n#SBATCH -t 5 --mem=7G -n 1\n#SBATCH --mem=6G\nrun\n', 'mem', '8G'))
      .toBe('#SBATCH --mem=8G\n#SBATCH -t 5 -n 1\nrun\n')
  })

  it('leaves values and comments that look like the option alone', () => {
    for (const line of ['#SBATCH --comment "--mem=1G"', '#SBATCH --comment="a --mem=1G b"', '#SBATCH -t 5 # --mem=1G',
      '#SBATCH -J --mem=1G', '##SBATCH --mem=1G'])
      expect(setDirective(`${line}\nrun\n`, 'mem', '8G')).toContain(line)
  })

  it('changes only the first part of a heterogeneous job, the one measured', () => {
    expect(setDirective('#SBATCH --mem=9G\n#SBATCH hetjob\n#SBATCH --mem=1G\n', 'mem', '8G'))
      .toBe('#SBATCH --mem=8G\n#SBATCH hetjob\n#SBATCH --mem=1G\n')
  })

  it('leaves lines after the first command alone, and keeps Windows line ends', () => {
    const late = '#!/bin/bash\r\npython x.py\r\n#SBATCH --mem=1G\r\n'
    expect(setDirective(late, 'mem', '8G')).toBe('#!/bin/bash\r\n#SBATCH --mem=8G\r\npython x.py\r\n#SBATCH --mem=1G\r\n')
  })
})
