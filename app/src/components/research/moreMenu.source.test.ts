// The more menu on each row of a cluster's tools (AI agents, GitHub...). Owner, 2026-12-15, on the round "..." next to
// Sign in: "bad design, maybe the hamburger can be vertical". It uses the cluster card's vertical dots.
import { describe, expect, it } from 'vitest'

import sheet from './ResearchSheet.tsx?raw'
import card from '../ClusterCard.tsx?raw'

describe('tools row more menu', () => {
  it('uses the vertical dots, like the cluster card', () => {
    expect(sheet).toMatch(/trigger=\{<MoreVertical /)
    expect(sheet).not.toMatch(/<Ellipsis\b/)
    expect(card).toMatch(/trigger=\{<MoreVertical /)
  })
})
