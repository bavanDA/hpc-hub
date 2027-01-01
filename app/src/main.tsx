import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import App from './App'
import { BackendStopped } from './components/app/BackendStopped'
import { DemoBar } from './components/app/DemoBar'
import { installPageGuard } from './components/app/pageGuard'
import { inWebDemo } from './components/app/platform'
import { installSelectCopy } from './components/app/selectCopy'
import { installScrollbarsLast } from './components/app/scrollbarsLast'
import { installTextWrap } from './components/app/textWrap'
import { fileWindow, tabWindow } from './components/app/windowNumber'
import { FileWindowPage } from './components/chat/FileWindowPage'
import { installCatchers } from './components/report/catchers'
import { SettingsNotice } from './components/app/SettingsNotice'
import { PageBoundary } from './components/report/PageBoundary'
import { PartBoundary } from './components/report/PartBoundary'
import { TabWindow } from './components/terminals/window/TabWindowPage'
import './index.css'

installCatchers()
installSelectCopy()
installPageGuard()
installTextWrap()
installScrollbarsLast()
// the website's demo: a bar on top says it is one, and the app sits under it (index.css .web-demo)
if (inWebDemo) document.documentElement.classList.add('web-demo')

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* a popped-out file preview or tab window shows only that view */}
    {fileWindow ? <PageBoundary whole><FileWindowPage /></PageBoundary>
      : tabWindow ? <PageBoundary whole><TabWindow /></PageBoundary>
      : <PageBoundary whole><App /></PageBoundary>}
    {/* over every screen, and outside the app's own boundary: it must show even when the app's screens fail */}
    <PartBoundary name="backend stopped banner" className="fixed inset-x-0 top-0 z-[100] bg-bad-bg p-2">
      <BackendStopped /></PartBoundary>
    {!fileWindow && !tabWindow && <PartBoundary name="settings notice" quiet><SettingsNotice /></PartBoundary>}
    {inWebDemo && <DemoBar />}
  </StrictMode>,
)
