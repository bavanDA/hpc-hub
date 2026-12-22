// For app/mutation.test.ts: Stryker loads shard.mjs as it is, so it can't be TypeScript.
interface Place {
  line: number
  column: number
}
export function shardOf(
  mutant: { file: string; mutatorName: string; location: { start: Place; end: Place } },
  count: number,
): number
export function parseShard(said: string | undefined): [number, number]
interface Mutant {
  id: string
  fileName: string
  mutatorName: string
  location: { start: Place; end: Place }
}
interface Checker {
  init(): Promise<void>
  group(mutants: Mutant[]): string[][]
  check(mutants: Mutant[]): Promise<Record<string, { status: string; reason?: string }>>
}
export const strykerPlugins: { kind: 'Checker'; name: 'shard'; injectableClass: new () => Checker }[]
