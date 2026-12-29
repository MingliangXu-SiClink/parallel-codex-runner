import { useEffect, useRef, useState } from 'react'
import { NativeChatQueuedMessageList } from '@upstream/components/native-chat/queue/NativeChatQueuedMessageList'
import { NativeChatComposerNotices } from '@upstream/components/native-chat/composer/controls/NativeChatComposerNotices'
import { NativeChatComposerEditorOwner } from '@upstream/components/native-chat/composer/editor/native-chat-composer-editor-owner'
import { closeNativeChatEditDraft } from '@upstream/components/native-chat/drafts/native-chat-composer-draft-memory'
import { openNativeChatEditDraft, readNativeChatComposerDraft } from '@upstream/components/native-chat/drafts/native-chat-composer-draft-store'
import type { QueuedMessageInlineEditor } from '@upstream/components/native-chat/queue/editing/native-chat-queued-edit-session'
import type { StructuredAgentSessionQueuedMessagesController } from '@upstream/components/native-chat/queue/use-structured-agent-session-queued-messages'
import type { QueuedEditAttachTarget } from '@upstream/components/native-chat/queue/editing/NativeChatQueuedMessageComposer'
import { request, type QueueState } from './bridge'
import { useTranslate } from './translations'

type Edit = { id: string; original: string; scope: string }
type QueueChange =
  | { action: 'manage' }
  | { action: 'remove'; id: string }
  | { action: 'edit'; id: string; original: string; text: string }
  | { action: 'move'; id: string; anchor: string; after: boolean }

export function PCRQueue({ context, state, focusComposer }: {
  context: string
  state: QueueState
  focusComposer: () => void
}) {
  const t = useTranslate()
  const [pending, setPending] = useState<QueueChange | null>(null)
  const inFlight = useRef(false)
  const [edit, setEdit] = useState<Edit | null>(null)
  const editRef = useRef<Edit | null>(null)

  const cancelEdit = () => {
    if (editRef.current) closeNativeChatEditDraft(editRef.current.scope)
    editRef.current = null
    setEdit(null)
  }
  useEffect(() => () => {
    if (editRef.current) closeNativeChatEditDraft(editRef.current.scope)
  }, [])
  useEffect(() => {
    if (edit && !state.items.some(item => item.id === edit.id && !item.sending)) cancelEdit()
  }, [edit, state.items])

  const perform = async (change: QueueChange) => {
    if (inFlight.current) return false
    inFlight.current = true
    setPending(change)
    try {
      return await request<boolean>({ kind: 'queueAction', context, scope: state.scope, ...change })
    } catch {
      return false
    } finally {
      inFlight.current = false
      setPending(null)
    }
  }
  const editor: QueuedMessageInlineEditor | undefined = edit ? {
    messageId: edit.id,
    draftScopeKey: edit.scope,
    text: edit.original,
    acquiring: false,
    saving: pending?.action === 'edit',
    canSave: pending === null,
    imagesCapable: false,
    change: () => {},
    save: () => {
      const text = readNativeChatComposerDraft(edit.scope).text
      if (!text.trim()) return
      void perform({ action: 'edit', id: edit.id, original: edit.original, text })
        .then(accepted => { if (accepted && editRef.current?.scope === edit.scope) cancelEdit() })
    },
    cancel: cancelEdit
  } : undefined
  const transport: QueuedEditAttachTarget['transport'] & { acceptsAttachments: boolean } = {
    capturePresentation: () => () => true,
    send: () => false,
    dispatchCommand: async () => ({ handled: false, accepted: false, error: null }),
    optionsSurface: {
      getSnapshot: () => [],
      setOption: async () => ({ snapshot: [] }),
      invokeAction: async () => ({ snapshot: [] }),
      subscribe: () => () => {}
    },
    optionSnapshot: [],
    sessionCommands: [],
    acceptsImages: false,
    acceptsAttachments: false,
    onError() {},
    runtime: 'local',
    sessionId: context,
    runtimeEnvironmentId: null
  }
  const attach: QueuedEditAttachTarget = {
    terminalTabId: context,
    agent: 'codex',
    transport
  }
  const controller: StructuredAgentSessionQueuedMessagesController = {
    cards: state.items.map((item, position) => ({
      messageId: item.id,
      position,
      text: item.text,
      state: 'waiting',
      hold: item.sending ? 'sending' : item.paused ? 'paused' : 'turn',
      // PCR admits queued prompts after the existing countdown.
      waitsForAgent: true
    })),
    queueCapable: false,
    clearCapable: false,
    pause: null,
    queuePending: null,
    resume: async () => false,
    clear: async () => false,
    steer: async () => {},
    steerHead: undefined,
    pending: id => pending?.action === 'remove' && pending.id === id ? 'delete' : null,
    remove: async id => { await perform({ action: 'remove', id }) },
    editCapable: true,
    edit: async id => {
      const item = state.items.find(item => item.id === id && !item.sending)
      if (!item || editRef.current || inFlight.current) return
      const next = { id, original: item.text, scope: 'queued-edit:pcr:' + state.scope + ':' + id }
      openNativeChatEditDraft(next.scope, { text: next.original, images: [] })
      editRef.current = next
      setEdit(next)
    },
    editor,
    isWorking: false,
    reorder: {
      scope: state.scope,
      pending: pending !== null,
      move: async (id, target) => {
        const last = state.items.findLast(item => !item.sending)
        const anchor = target.afterMessageId ?? target.beforeMessageId ?? last?.id
        if (!anchor || anchor === id) return
        await perform({ action: 'move', id, anchor, after: target.beforeMessageId == null })
      }
    }
  }
  return (
    <NativeChatComposerEditorOwner>
      <NativeChatQueuedMessageList controller={controller} chatWorktreeId={null}
        steerHeld focusComposer={focusComposer} editAttachTo={attach} />
      <div className="mx-auto w-full max-w-(--chat-content-max-width) px-4">
        <NativeChatComposerNotices notices={[{
          kind: 'host', tone: 'muted', key: 'pcr-queue-status', text: state.status,
          action: { label: t('pcr.manageQueue', 'Manage queue'), onClick: () => void perform({ action: 'manage' }) }
        }]} />
      </div>
    </NativeChatComposerEditorOwner>
  )
}
