export type Choice = { value: string; label: string }
export type Item = { id: string; title: string; detail: string; projectId?: string }
export type ChatAppearance = {
  width?: 'comfortable' | 'wide' | 'full'
  fontSize?: number
  codeFontSize?: number
  contrast?: number
  fontFamily?: string
  linkClick?: 'actions' | 'open' | 'none'
}
export type Preference = { value: string; options: Choice[] }
export type SidebarRow = { id: string; title: string; detail: string; updated?: string; model?: string; signal?: WorkspaceTab['state']; status?: string; pinned: boolean; busy: boolean }
export type SidebarState = {
  machine: string; selectedProject?: string; selectedChat?: string
  projects: SidebarRow[]; chats: SidebarRow[]; computers: SidebarRow[]
  canAdd: boolean; canImport: boolean; canCreate: boolean; switchingMachine: boolean; canUndo: boolean
  projectsNotice?: string; chatsNotice?: string; connectionError?: string; searchRequest: number; query: string
}
export type WorkspaceTab = { agent: number; label: string; status: string
  mark: { strokes: { x:number; y:number; w:number; h:number; angle:number }[]; color: number }
  excerpt?: string; activity?: string
  state: 'working' | 'blocked' | 'monitoring' | 'idle' | 'interrupted' | 'failed' | 'done' | 'unverifiable'; recommendation?: string; synthesis: boolean }
export type UsageWindow = { id: string; usedPercent?: number; windowMinutes?: number; resetsAt?: number }
export type UsageLimit = { id: string; name: string; windows: UsageWindow[] }
export type UsageSample = { fetchedAt: number; limits: UsageLimit[] }
export type CodexUsage = {
  limits: UsageLimit[]; plan?: string; fetchedAt: number; status: string; notice?: string; bindings?: string
  animateOverlays: boolean; refreshing: boolean; mode: 'compact' | 'verbose'; display: 'used' | 'remaining'
  accounts?: { id: string; label: string; detail?: string; active: boolean }[]
  accountError?: string; switching: boolean; history: UsageSample[]
}
export type WorkbenchState = {
  usage?: CodexUsage
  sidebar?: SidebarState
  review?: {id: string; title: string; detail: string; isDiff: boolean; visible: boolean}
  route: 'usage' | 'tabs' | 'sidebar' | 'settings' | 'jump' | 'rename' | 'delete' | 'run' | 'queue' | 'add'
  token: string
  page: string
  locale: string
  dark: boolean
  title: string
  blockReason?: string
  settingsRow?: string
  projects: Item[]
  conversations: Item[]
  choices: Record<string, Preference>
  completion: boolean
  expandWork: boolean
  chat: ChatAppearance
  textScale: number
  fonts: string[]
  count: number
  maximum: number
}
declare global {
  interface Window {
    pcrShowWorkbench: (state: WorkbenchState) => void
  }
}
export function send<Result = void>(token: string, action: string, values: Record<string, unknown> = {}): Promise<Result> {
  return window.webkit.messageHandlers.pcrWorkbench.postMessage({ token, action, ...values })
}

// The upstream settings sidebar only shows onboarding when a host supplies a checklist.
export function useSettingsSetupGuideProgress() {
  return { ready: false, doneCount: 0, total: 0 }
}
