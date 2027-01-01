import { Check } from 'lucide-react'

/** A checkbox's look; its click goes on to the row it stands in. */
export function PickBox({ on, label }: { on: boolean; label: string }) {
  return (
    <button type="button" role="checkbox" aria-checked={on} aria-label={label}
      className={`grid size-5 shrink-0 place-items-center rounded-[5px] border-[1.5px] ${
        on ? 'border-accent bg-accent text-on-accent' : 'border-line-strong'}`}>
      {on && <Check size={14} strokeWidth={3} />}</button>
  )
}
