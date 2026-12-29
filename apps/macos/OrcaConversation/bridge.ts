import type { NativeChatMessage } from '@upstream-shared/native-chat/native-chat-types'
import type { SessionOptionDescriptor } from '@upstream-shared/native-chat/input/native-chat-session-options'

export type ExecutionField = {
  id: 'model' | 'effort' | 'fast'
  label: string
  title: string
  value: string
  choices: { label: string; value: string }[]
}
export type ExecutionStage = {
  id: 'candidates' | 'synthesis'
  count: number
  locked: boolean
  groups: { id: string; title: string; count: number }[]
  fields: ExecutionField[]
}
export type ExecutionChange =
  | { action: 'open' | 'close' | 'more' | 'retry' }
  | { action: 'count' | 'step' | ExecutionField['id']; stage: ExecutionStage['id']; value: string; group?: string }

export type ComposerState = {
  scope: string
  workspace?: { name: string; path: string; machine?: string }
  continuationLabel?: string
  text: string
  selection?: { location: number; length: number }
  placeholder: string
  settingsTitle: string
  settingsDetail: string
  executionGeneration: number
  canConfigure: boolean
  execution?: { maximum: number; working: boolean; stages: ExecutionStage[]; error?: string }
  options: SessionOptionDescriptor[]
  actions: {value: string; label: string}[]
  readOnly: boolean
  notice?: string
  canSubmit: boolean
  stopsRun: boolean
  stopDisabled: boolean
  stopping: boolean
  focusSequence: number
}

export type QueueState = {
  scope: string
  status: string
  items: { id: string; text: string; sending: boolean; paused: boolean }[]
}

export type QuestionState = {
  id: string
  blocking: boolean
  questions: {
    id: string
    header: string
    question: string
    options?: { label: string; description: string }[]
    isOther?: boolean
    isSecret?: boolean
  }[]
  values: Record<string, string>
}

export type Snapshot = {
  answerOnly?: boolean
  branches?: {
    run: string; selected?: number; displayed?: number; adopted?: number
    enabled: boolean; compact: boolean; items: import('./workbench-state').WorkspaceTab[]
    promptID?: string; answerID?: string; canUse: boolean; reason?: string; partial: boolean; canReevaluate: boolean
  }
  context: string
  generation: string
  attachmentRevision?: number
  language: string
  dark: boolean
  chatAppearance?: import('./workbench-state').ChatAppearance
  textScale: number
  working: boolean
  loading: boolean
  expandWork: boolean
  workingStartedAt?: number
  workedSeconds?: number
  activity?: string
  composer?: ComposerState
  queue?: QueueState
  questions?: QuestionState[]
  search?: {query: string; request: string}
  reveal?: {id: string; request: string}
  messages: NativeChatMessage[]
}

export type NativeCommand = 'find' | 'findNext' | 'findPrevious' | 'latest'
type Publication = Omit<Snapshot, 'messages'> & { messages?: Snapshot['messages'] }
/** Rows `upserts` replace or append after the transcript is cut to `trimCount` rows. */
export type MessagesPatch = { trimCount: number; upserts: Array<{ index: number; message: unknown }> }
type PatchPublication = Omit<Snapshot, 'messages'> & { messagesPatch?: MessagesPatch }

type NativeMessage =
  | { kind: 'branchBounds'; context: string; rect?: number[] }
  | { kind: 'branch'; action: 'select' | 'move' | 'list' | 'use' | 'review'; context: string; run: string; agent: number; target?: number; after?: boolean }
  | { kind: 'ready' | 'error' | 'clipboard' }
  | { kind: 'linkSettings'; context: string }
  | { kind: 'frame'; context: string; generation: string }
  | { kind: 'copy'; text: string }
  | { kind: 'image' | 'saveImage'; context: string; id: string; token?: string }
  | { kind: 'toolPreview' | 'toolOutput'; context: string; id: string; eventId?: number }
  | { kind: 'toolClosed'; context: string; id: string; eventId: number }
  | { kind: 'registerImage'; context: string; id: string; src: string }
  | { kind: 'copyPNG'; data: string }
  | { kind: 'link'; context: string; id?: string; href?: string; filePath?: string; line?: number | null }
  | { kind: 'draft'; context: string; scope: string; text: string; location?: number; length?: number }
  | { kind: 'composerAction'; context: string; scope: string; action: string; text?: string }
  | ({ kind: 'composerExecution'; context: string; scope: string; generation: number } & ExecutionChange)
  | { kind: 'dictation'; context: string; scope: string; session: string; action: 'start' | 'finish' | 'cancel' }
  | { kind: 'composerOption'; context: string; scope: string; option: string; value: string }
  | { kind: 'queueAction'; context: string; scope: string; action: 'manage' | 'remove' | 'edit' | 'move';
      id?: string; original?: string; text?: string; anchor?: string; after?: boolean }
  | { kind: 'questionDraft' | 'questionAnswer'; context: string; id: string; answers: Record<string, string> }

declare global {
  interface Window {
    api: { ui: { writeClipboardImage(data: string): Promise<void>; writeClipboardText(text: string): Promise<void>; markPlainTextContextMenuTarget(): void } }
    pcrPresent(snapshot: Publication): void
    pcrPatchMessages(patch: PatchPublication): boolean
    pcrInvoke(command: NativeCommand): void
    webkit?: { messageHandlers?: { pcrConversation?: { postMessage(message: NativeMessage): Promise<unknown> } } }
  }
}

export async function request<Result>(message: NativeMessage): Promise<Result> {
  const host = window.webkit?.messageHandlers?.pcrConversation
  if (!host) throw new Error('The PCR conversation host is unavailable.')
  return await host.postMessage(message) as Result
}

export function post(message: NativeMessage): void {
  void request(message).catch(() => {})
}

window.api = {
  ui: {
    writeClipboardImage: async data => { await request({ kind: 'copyPNG', data }) },
    writeClipboardText: async (text) => { await request({ kind: 'copy', text }) },
    markPlainTextContextMenuTarget() {}
  }
}
