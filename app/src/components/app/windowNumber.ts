/** A tab shown in a window of its own (terminals/window/): that window's number. 0 in the main window. Apart from
 * platform.ts, which many tests replace whole. */
export const tabWindow = typeof location === 'undefined' ? 0
  : Number(new URLSearchParams(location.search).get('window')) || 0
