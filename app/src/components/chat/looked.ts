// Which question showed when you went to a tab's terminal: a Yes to something the chat can't show whole waits for that
// (AskAnswers.tsx). Kept here, outside the view: a phone's Chat is gone while the terminal shows.
import { chatState } from './useChat'

const at = new Map<string, string>()  // tab key -> the question's id

/** You go to the tab's terminal: its question, if one shows, counts as looked at. */
export function toTerminal(key: string) {
  const id = chatState(key).screen?.ask?.id
  if (id) at.set(key, id)
}

export const looked = (key: string, id: string | undefined) => !!id && at.get(key) === id
