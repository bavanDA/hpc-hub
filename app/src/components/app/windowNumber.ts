/** A tab or popped-out file preview shown in a window of its own: that window's number. 0 in the main window.
 * Apart from platform.ts, which many tests replace whole. */
export const tabWindow = typeof location === 'undefined' ? 0
  : Number(new URLSearchParams(location.search).get('window')) || 0

/** True when this native window was opened as a popped-out file preview (FileWindowPage). */
export const fileWindow = typeof location === 'undefined' ? false
  : new URLSearchParams(location.search).get('fileView') === '1'
