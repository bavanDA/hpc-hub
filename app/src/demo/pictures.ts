// The pictures in the demo's chats (where they are from: pictures/CREDITS.md), and the ones you add yourself.
import mine from './pictures/fig2_skill.webp?inline'
import fig1 from './pictures/graphcast-fig1.webp?inline'
import fig2 from './pictures/graphcast-fig2.webp?inline'
import fig3d from './pictures/graphcast-fig3d.webp?inline'

const PASTES = '/home/jdoe/.hpc-hub/pastes'
export const FIG1 = `${PASTES}/paste-graphcast-fig1.webp`
export const FIG2 = `${PASTES}/paste-graphcast-fig2.webp`
export const FIG3D = `${PASTES}/paste-graphcast-fig3d.webp`
const ALL: Record<string, string> = { [FIG1]: fig1, [FIG2]: fig2, [FIG3D]: fig3d, '/home/jdoe/heatwave/figures/fig2_skill.png': mine }

/** The picture at path as base64; undefined for any other file. */
export const pictureAt = (path: string): string | undefined => ALL[path]?.split(',')[1]

let added = 0
export const answers: Record<string, unknown> = { 'terminals.paste_image': () => `${PASTES}/paste-demo-${++added}.png` }
