// WebKitGTK (the Linux app) without hardware acceleration paints every scrollbar after the page, over whatever covers
// it: the scrollbar of a list ran through the menu opened above it. index.css hides them there while a menu is open.
// Elsewhere scrollbars are painted in their place, and hiding one that takes room would move the page.

/** True in the Linux app; an Android phone and a browser built on Chromium or Firefox are not it. */
export function paintsScrollbarsLast(userAgent: string): boolean {
  return userAgent.includes('Linux') && !/Android|Chrome|Chromium|Firefox/.test(userAgent)
}

type Root = { dataset: Record<string, string | undefined> }

export function installScrollbarsLast(root: Root = document.documentElement, userAgent = navigator.userAgent) {
  if (paintsScrollbarsLast(userAgent)) root.dataset.scrollbarsLast = ''
}
