import { autocompletion, type Completion, type CompletionContext, type CompletionResult } from '@codemirror/autocomplete'
import type { Extension } from '@codemirror/state'
import { Decoration, type DecorationSet, type EditorView, MatchDecorator, ViewPlugin, type ViewUpdate } from '@codemirror/view'

import { t, type TextKey } from '../../i18n'

/** The options people use most, with what they mean in plain words (the text's key under code.slurm). */
const SBATCH_FLAGS = [
  { flag: 'job-name', info: 'code.slurm.jobName', value: 'myjob' },
  { flag: 'partition', info: 'code.slurm.partition' },
  { flag: 'time', info: 'code.slurm.time', value: '01:00:00' },
  { flag: 'mem', info: 'code.slurm.mem', value: '16G' },
  { flag: 'mem-per-cpu', info: 'code.slurm.memPerCpu', value: '4G' },
  { flag: 'cpus-per-task', info: 'code.slurm.cpusPerTask', value: '4' },
  { flag: 'ntasks', info: 'code.slurm.ntasks', value: '1' },
  { flag: 'ntasks-per-node', info: 'code.slurm.ntasksPerNode', value: '1' },
  { flag: 'nodes', info: 'code.slurm.nodes', value: '1' },
  { flag: 'gres', info: 'code.slurm.gres', value: 'gpu:1' },
  { flag: 'gpus', info: 'code.slurm.gpus', value: '1' },
  { flag: 'account', info: 'code.slurm.account' },
  { flag: 'qos', info: 'code.slurm.qos' },
  { flag: 'output', info: 'code.slurm.output', value: '%x-%j.out' },
  { flag: 'error', info: 'code.slurm.error', value: '%x-%j.err' },
  { flag: 'array', info: 'code.slurm.array', value: '1-10' },
  { flag: 'mail-type', info: 'code.slurm.mailType', value: 'END,FAIL' },
  { flag: 'mail-user', info: 'code.slurm.mailUser' },
  { flag: 'chdir', info: 'code.slurm.chdir' },
  { flag: 'constraint', info: 'code.slurm.constraint' },
  { flag: 'exclusive', info: 'code.slurm.exclusive' },
  { flag: 'dependency', info: 'code.slurm.dependency', value: 'afterok:' },
] satisfies { flag: string; info: TextKey; value?: string }[]

const directive = new MatchDecorator({
  regexp: /^(#SBATCH)(\s+--?[\w-]+)?(=|\s+)?(\S*)/gm,
  decorate: (add, from, _to, m) => {
    add(from, from + m[1].length, Decoration.mark({ class: 'cm-sbatch' }))
    let at = from + m[1].length
    if (m[2]) {
      add(at, at + m[2].length, Decoration.mark({ class: 'cm-sbatch-flag' }))
      at += m[2].length
    }
    if (m[3]) at += m[3].length
    if (m[4]) add(at, at + m[4].length, Decoration.mark({ class: 'cm-sbatch-value' }))
  },
})

const marks = ViewPlugin.fromClass(class {
  decorations: DecorationSet
  constructor(view: EditorView) { this.decorations = directive.createDeco(view) }
  update(u: ViewUpdate) { this.decorations = directive.updateDeco(u, this.decorations) }
}, { decorations: (p) => p.decorations })

function source(partitions: () => string[]) {
  return (ctx: CompletionContext): CompletionResult | null => {
    const line = ctx.state.doc.lineAt(ctx.pos)
    const before = line.text.slice(0, ctx.pos - line.from)
    if (!/^#SBATCH\b/.test(before)) return null
    const part = before.match(/(?:--partition[=\s]|-p\s+)([\w-]*)$/)
    if (part) {
      const options: Completion[] = partitions().map((p) => ({ label: p, type: 'enum', detail: t('code.slurm.queue') }))
      return options.length ? { from: ctx.pos - part[1].length, options, validFor: /^[\w-]*$/ } : null
    }
    const word = before.match(/(?<![\w-])[\w-]*$/)![0], dashes = word.indexOf('--')
    if (dashes < 0) return null
    return {
      from: ctx.pos - word.length + dashes + 2,
      options: SBATCH_FLAGS.map((f: { flag: string; info: TextKey; value?: string }) => ({ label: f.flag,
        detail: t(f.info), type: 'property', apply: f.flag === 'exclusive' ? f.flag : `${f.flag}=${f.value ?? ''}` })),
      validFor: /^[\w-]*$/,
    }
  }
}

/** #SBATCH lines stand out, and "#SBATCH --" offers the common options, with the queues after --partition.
 *  partitions is asked each time, so it can fill in after the file opens. */
export function slurm(opts: { partitions?: () => string[] } = {}): Extension {
  return [marks, autocompletion({ override: [source(opts.partitions ?? (() => []))], icons: false })]
}
