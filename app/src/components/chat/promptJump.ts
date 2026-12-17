// Jumping up and down between your prompts in the chat, as the terminal's history bar does.

export type PromptSpot = { id: string; top: number }

/** Breathing room kept above a prompt when jumping to it. */
export const PROMPT_PAD = 16
const SLOP = 8  // a prompt within this many pixels of the top counts as current, not above or below

/** Measure every user prompt in the chat list, in conversation order, as offsets in the list's scroll coordinates. */
export function promptSpots(list: HTMLElement, content: HTMLElement): { spot: PromptSpot; el: HTMLElement }[] {
  const origin = list.getBoundingClientRect().top - list.scrollTop
  return Array.from(content.querySelectorAll<HTMLElement>('[data-prompt]'), (el) => ({
    spot: { id: el.dataset.prompt ?? '', top: el.getBoundingClientRect().top - origin },
    el,
  }))
}

/** The prompt above (dir = -1) or below (dir = 1), or undefined when none is left in that direction.
 *  When stepping from a prompt we already jumped to, step by index so prompts near the end (which cannot scroll
 *  all the way to the top) still step cleanly in both directions. */
export function nextPrompt(
  prompts: PromptSpot[],
  dir: 1 | -1,
  opts: { jumpedId: string | null; scrollTop: number; atEnd: boolean },
): PromptSpot | undefined {
  if (!prompts.length) return undefined
  if (opts.jumpedId !== null) {
    const idx = prompts.findIndex((p) => p.id === opts.jumpedId)
    if (idx !== -1) return prompts[idx + dir]
  }
  if (dir < 0) {
    for (let i = prompts.length - 1; i >= 0; i--) {
      if (prompts[i].top < opts.scrollTop - SLOP) return prompts[i]
    }
    return undefined
  }
  if (opts.atEnd) return undefined
  return prompts.find((p) => p.top > opts.scrollTop + PROMPT_PAD + SLOP)
}

/** The prompt loaded just before `beforeId` after an `earlier()` read, or the newest loaded one if none was held. */
export function earlierPrompt(prompts: PromptSpot[], beforeId: string | null): PromptSpot | undefined {
  if (!prompts.length) return undefined
  if (beforeId === null) return prompts[prompts.length - 1]
  const idx = prompts.findIndex((p) => p.id === beforeId)
  return idx > 0 ? prompts[idx - 1] : undefined
}
