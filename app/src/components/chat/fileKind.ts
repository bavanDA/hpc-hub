// Which files the file viewer (FileView.tsx) shows as more than text: a web page, Markdown, a PDF or a picture.

export type FileKind = 'html' | 'md' | 'pdf' | 'image' | 'other'

const KINDS: [RegExp, FileKind][] = [[/\.html?$/i, 'html'], [/\.(md|markdown)$/i, 'md'], [/\.pdf$/i, 'pdf'],
  [/\.(png|jpe?g|gif|webp|svg|bmp)$/i, 'image']]  // the pictures files.read sends whole (api/methods/files.py)

export const fileKind = (path: string): FileKind => KINDS.find(([re]) => re.test(path))?.[1] ?? 'other'

/** Shown in the viewer first, with Open in Code there: a path in a chat reply that is one of these. */
export const previewable = (path: string) => fileKind(path) !== 'other'
