import { TriangleAlert } from 'lucide-react'

/** Above a PDF that was made without some of the paper's files: what the backend says is missing. */
export function LeftOut({ note }: { note: string }) {
  if (!note) return null
  return (
    <p role="status" className="flex shrink-0 items-start gap-2 border-b border-line bg-raised px-4 py-2 text-sm">
      <TriangleAlert size={15} className="mt-0.5 shrink-0 text-warn" /> <span className="min-w-0">{note}</span>
    </p>
  )
}
