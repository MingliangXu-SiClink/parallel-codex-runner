import { create } from 'zustand'
import { acceptedAgentStatuses } from '@upstream/store/slices/agent-status/status-ownership/accepted-agent-statuses'
import type { GlobalSettings } from '@upstream-shared/settings/global-settings-types'
import type { UsagePercentageDisplay } from '@upstream-shared/agent-usage/display/usage-percentage-display'

type HostStore = {
  activeModal: 'none'
  openSettingsTarget: (target: { sectionId?: string }) => void
  openSettingsPage: () => void
  settingsSearchInputQuery: string
  setSettingsSearchQuery: (query: string) => void
  settings: Partial<GlobalSettings>
  keybindings: Record<string, never>
  agentStatusByPaneKey: ReturnType<typeof acceptedAgentStatuses>
  usagePercentageDisplay: UsagePercentageDisplay
  setUsagePercentageDisplay: (display: UsagePercentageDisplay) => void
  statusBarUsageFormat: { template: string }
  recordFeatureInteraction: (feature: string) => void
}

export const useAppStore = create<HostStore>(set => ({
  activeModal: 'none',
  openSettingsTarget: () => {},
  openSettingsPage: () => window.dispatchEvent(new Event('pcr-open-link-settings')),
  settingsSearchInputQuery: '', setSettingsSearchQuery: query => set({ settingsSearchInputQuery: query }),
  settings: {}, keybindings: {}, agentStatusByPaneKey: acceptedAgentStatuses([]),
  usagePercentageDisplay: 'used', statusBarUsageFormat: { template: '' },
  setUsagePercentageDisplay: display => set({ usagePercentageDisplay: display }),
  recordFeatureInteraction: () => {}
}))

// A hidden WKWebView can pause transitions indefinitely. Finish only palette
// transitions on an actual theme switch so text and surfaces change together.
// Normal hover, focus and motion on an unchanged page keep their timing.
export function setPageTheme(dark: boolean) {
  const root = document.documentElement
  if (root.classList.contains('dark') === dark) return
  root.classList.toggle('dark', dark)
  for (const animation of document.getAnimations()) {
    if (animation instanceof CSSTransition &&
        /(?:color|fill|stroke|shadow)$/.test(animation.transitionProperty)) {
      animation.finish()
    }
  }
}

export function setAppearance(dark: boolean, textScale: number, overrides?: import('./workbench-state').ChatAppearance) {
  setPageTheme(dark)
  const theme = dark ? 'dark' : 'light'
  // Menus portaled to the document live outside the chat's inherited text sizing.
  const style = document.documentElement.style
  if (style.getPropertyValue('--pcr-text-scale') !== String(textScale)) {
    style.setProperty('--pcr-text-scale', String(textScale))
  }
  const nativeChatAppearance = { fontSize: Math.round(16 * textScale), codeFontSize: Math.round(12 * textScale), ...overrides }
  const previous = useAppStore.getState().settings
  if (theme === previous.theme && JSON.stringify(previous.nativeChatAppearance) === JSON.stringify(nativeChatAppearance)) return
  useAppStore.setState({ settings: { theme, nativeChatAppearance } })
}
