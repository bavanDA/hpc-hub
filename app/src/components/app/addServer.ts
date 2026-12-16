// Settings, Clusters: Add a server (2026-12-15, owner: "bottom of clusters page + settings"). Settings is a window over
// the main one, so its button closes it and opens the same Add a server window on the Clusters page, as the Clusters
// page's own button and the welcome's "My cluster isn't here" do (draft.ts keeps the form). Drawn by AddServerRow.
import { t } from '../../i18n'
import type { Go } from '../../nav'
import { openDraft } from '../clusters/addServer/draft'

/** Settings closes, the Add a server window opens, and Clusters (where it is drawn) shows. */
export function openAddServer(close: () => void, go: Go): void {
  close()
  openDraft()
  go('clusters')
}

/** What search looks in: the words as shown. */
export const addServerWords = (): string =>
  [t('app.settings.servers'), t('app.settings.serversNote'), t('clusters.addServer.open')].join(' ')
