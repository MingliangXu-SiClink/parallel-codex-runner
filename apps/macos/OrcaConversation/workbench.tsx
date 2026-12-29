import './usage-footer.css'
import { createRoot } from 'react-dom/client'
import { lazy, Suspense } from 'react'
import { TooltipProvider } from '@upstream/components/ui/tooltip'
import { LocaleContext, setLocale } from './translations'
import { setPageTheme, useAppStore } from './session-store'
import { SettingsPage } from './settings-page'
import { AddAgentsDialog, ConversationDialog, JumpPalette, NativeDialog } from './workbench-dialogs'
import { send } from './workbench-state'

import { WorkspaceTabBar } from './workspace-tabs'
import { ProjectSidebar } from './sidebar'
const UsageFooter = lazy(() => import('./usage-footer'))

const root = createRoot(document.getElementById('root')!, {
  onUncaughtError: () => { void send('', 'failed') }
})
let lastToken: string | undefined
window.pcrShowWorkbench = state => {
  if (lastToken !== state.token) useAppStore.getState().setSettingsSearchQuery('')
  lastToken = state.token
  if (['sidebar', 'tabs', 'usage'].includes(state.route)) document.documentElement.style.fontSize = 16 * state.textScale + 'px'
  document.documentElement.toggleAttribute('data-inactive-usage', state.route === 'usage' && !state.usage?.animateOverlays)
  if (state.route === 'usage' && state.usage) {
    useAppStore.setState({ usagePercentageDisplay: state.usage.display,
      setUsagePercentageDisplay: display => { void send(state.token, 'display', { value: display }) } })
  }
  setLocale(state.locale)
  setPageTheme(state.dark)
  root.render(<LocaleContext.Provider value={state.locale}><TooltipProvider>
    {state.route === 'usage' && state.usage ? <Suspense fallback={null}><UsageFooter key={state.token} state={state} usage={state.usage} /></Suspense>
      : state.route === 'tabs' ? <WorkspaceTabBar state={state} />
      : state.route === 'sidebar' && state.sidebar ? <ProjectSidebar key={state.sidebar.machine} state={state} />
      : state.route === 'settings' ? <SettingsPage key={state.token} state={state} />
      : state.route === 'jump' ? <JumpPalette key={state.token} state={state} />
      : state.route === 'run' || state.route === 'queue' ? <NativeDialog key={state.token} state={state} />
      : state.route === 'add' ? <AddAgentsDialog key={state.token} state={state} />
      : <ConversationDialog key={state.token} state={state} />}
  </TooltipProvider></LocaleContext.Provider>)
}
void send('', 'ready')
