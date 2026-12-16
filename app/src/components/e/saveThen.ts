// Save, Don't save or Cancel (SaveAsk): Save goes on only once it saved.

/** Save, then go on only when it saved: a save that fails says why itself and leaves you where you were. */
export async function saveThen(save: () => Promise<boolean>, go: () => void): Promise<void> {
  if (await save()) go()
}
