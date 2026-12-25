export type Entry = {
  name: string
  kind: string  // d folder, f file, l broken link...
  size: number
  mtime: number  // seconds
}

export type Listing = { path: string; entries: Entry[] }

/** home, project or scratch: the kind of a storage place (hpc_hub/files/remote_fs.py Place.kind). */
export type PlaceKind = 'home' | 'project' | 'scratch' | ''
/** label: the cluster's or the backend's English name (the app shows placeLabel); group: "mygroup" in
 * "Project (mygroup)". kind and group are missing from an older backend. */
export type Place = { label: string; path: string; kind?: PlaceKind; group?: string }

export type FileData = {
  kind: 'text' | 'image' | 'pdf' | 'binary'
  mime: string
  size: number
  text?: string
  data?: string  // base64, for images and PDFs
  cut: boolean  // text only: the file goes on past the limit
}

export type CopyPlan = { sizes: { name: string; size: number }[]; total: number }

export type Transfer = {
  id: string
  title: string
  name?: string  // what is copied ("results", "3 items"); missing from an older backend
  local?: 'upload' | 'download' | ''  // between this computer and a cluster; missing from an older backend
  how: 'laptop' | 'globus' | 'cluster'
  done: number  // bytes, or files for Globus
  total: number
  status: string  // "" while a copy through the laptop runs: show done of total
  finished: boolean
  error: string
  cancelling?: boolean  // a cancel is asked and the copy still runs (status and error come in the app's language)
  cancelled?: boolean  // it ended by a cancel
  note?: string  // what a finished copy left out, to say instead of "Copied"
}

/** What Copy put aside, to paste on any cluster. */
export type Clip = { cluster: string; clusterName: string; path: string; name: string; folder: boolean }
/** What Copy or Move put aside: one or more entries of one folder. */
export type Held = { items: Clip[]; move: boolean }

export type SortKey = 'name' | 'size' | 'mtime'
export type Sort = { key: SortKey; desc: boolean }
