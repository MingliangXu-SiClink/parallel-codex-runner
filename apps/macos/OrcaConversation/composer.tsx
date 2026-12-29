import { useCallback, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type Ref } from 'react'
import { NativeChatComposerField } from '@upstream/components/native-chat/composer/editor/NativeChatComposerField'
import { NativeChatActionButton } from '@upstream/components/native-chat/composer/controls/NativeChatActionButton'
import { NativeChatComposerEditorOwner } from '@upstream/components/native-chat/composer/editor/native-chat-composer-editor-owner'
import { NativeChatRoomContext } from '@upstream/components/native-chat/native-chat-room-context'
import { closeNativeChatEditDraft } from '@upstream/components/native-chat/drafts/native-chat-composer-draft-memory'
import { openNativeChatEditDraft } from '@upstream/components/native-chat/drafts/native-chat-composer-draft-store'
import { insertNativeChatPastedText, type NativeChatComposerInput } from '@upstream/components/native-chat/composer/editor/native-chat-composer-input'
import type { NativeChatComposerHandle } from '@upstream/components/native-chat/composer/native-chat-composer-types'
import { useImeEnterGestureOwnership } from '@upstream/lib/text-input/ime/ime-composition-keyboard-event'
import { Folder, CornerDownRight, Server } from 'lucide-react'
import { Button } from '@upstream/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@upstream/components/ui/tooltip'
import { toast } from 'sonner'
import type { SessionOptionsSurface, SessionOptionDescriptor } from '@upstream-shared/native-chat/input/native-chat-session-options'
import { post, request, type ComposerState } from './bridge'
import { useTranslate } from './translations'
import { useComposerDictation } from './use-composer-dictation'
import { ExecutionPopover } from './execution-popover'

const noop = () => {}
const noOptions = []
const autocomplete = { mode: 'none' as const }
const mentionFiles = { files: [], loading: false, failed: false }

function ComposerWorkspace({ workspace, continuationLabel }: {
  workspace: NonNullable<ComposerState['workspace']>
  continuationLabel?: string
}) {
  const t = useTranslate()
  const textClass = 'min-w-0 overflow-x-clip text-ellipsis text-2xs whitespace-nowrap [text-box:trim-both_cap_alphabetic]'
  const copyName = async () => {
    try {
      await window.api.ui.writeClipboardText(workspace.name)
      toast.success(t('components.native-chat.copyMessage.copied', 'Copied'))
    } catch {
      toast.error(t('components.native-chat.composerWorkspace.copyFailed', 'Failed to copy'))
    }
  }
  return <div className="@container mt-1 flex h-5.5 min-w-0 shrink-0 items-center gap-1.5 px-3 text-2xs text-chat-foreground-faint">
    {continuationLabel && <span data-continuation-source className="mr-auto flex shrink-0 items-center gap-1 whitespace-nowrap text-xs text-muted-foreground">
      <CornerDownRight className="size-3.5" aria-hidden />
      {continuationLabel}
    </span>}
    {!continuationLabel && workspace.machine && <span className="hidden min-w-0 max-w-40 shrink items-center gap-1 @sm:flex">
      <Server className="size-3 shrink-0" aria-hidden />
      <span className={textClass} title={workspace.machine}>{workspace.machine}</span>
    </span>}
    <Tooltip>
      <TooltipTrigger asChild>
        <Button type="button" variant="ghost" size="xs" className="h-5.5 min-w-0 max-w-56 shrink justify-start"
          aria-label={t('components.native-chat.composerWorkspace.copyIdentity', 'Copy {{value0}}', { value0: workspace.name })}
          onClick={() => void copyName()}>
          <Folder className="size-3" aria-hidden />
          <span className={textClass}>{workspace.name}</span>
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" sideOffset={4}>{workspace.path}</TooltipContent>
    </Tooltip>
  </div>
}

export function PCRComposer({ state, context, inputHandle }: {
  state: ComposerState
  context: string
  inputHandle: Ref<NativeChatComposerHandle>
}) {
  const t = useTranslate()
  // Orca owns the live editor and undo history. PCR owns the durable draft.
  const editorScope = 'queued-edit:pcr:' + state.scope
  const input = useRef<NativeChatComposerInput>(null)
  const ime = useImeEnterGestureOwnership()
  const voice = useComposerDictation(context, state.scope, state.readOnly, input, ime.isComposing)
  const editRevision = useRef(0)
  const submitted = useRef(false)
  const [mounted, setMounted] = useState(false)
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState(state.text)
  const hasDraft = draft.trim().length > 0
  const optionsRef = useRef(state.options)
  optionsRef.current = state.options
  const optionSurface = useMemo<SessionOptionsSurface>(() => ({
    getSnapshot: () => optionsRef.current,
    subscribe: () => noop,
    invokeAction: async () => ({ snapshot: optionsRef.current }),
    setOption: async (option, value) => {
      const snapshot = await request<SessionOptionDescriptor[] | null>({
        kind: 'composerOption', context, scope: state.scope, option, value: String(value)
      })
      if (snapshot === null) throw new Error(t('pcr.optionChanged', 'This setting is no longer available.'))
      return { snapshot }
    }
  }), [context, state.scope, t])

  useLayoutEffect(() => {
    openNativeChatEditDraft(editorScope, { text: state.text, images: [] })
    setMounted(true)
    return () => closeNativeChatEditDraft(editorScope)
  }, [editorScope])

  useLayoutEffect(() => { setDraft(state.text) }, [state.text])
  useLayoutEffect(() => {
    if (!mounted) return
    const saved = state.selection
    input.current?.setSelectionRange(saved?.location ?? 0, saved ? saved.location + saved.length : 0)
  }, [mounted])
  useLayoutEffect(() => {
    if (state.focusSequence > 0) input.current?.focus()
  }, [state.focusSequence])

  const publishDraft = useCallback((text: string, field: NativeChatComposerInput) => {
    // Commit IME candidate text only when Orca's field says composing ended.
    if (ime.isComposing()) return
    const start = field.selectionStart
    const end = field.selectionEnd
    post({
      kind: 'draft', context, scope: state.scope, text,
      location: start ?? undefined,
      length: start !== null && end !== null ? end - start : undefined
    })
  }, [context, state.scope, ime])

  const updateDraft = (text: string, field: NativeChatComposerInput) => {
    editRevision.current += 1
    setDraft(text)
    publishDraft(text, field)
  }

  const act = useCallback(async (action: string, text?: string) => {
    const revision = editRevision.current
    try {
      const updated = await request<string | null>({
        kind: 'composerAction', context, scope: state.scope, action, text
      })
      if (updated !== null && editRevision.current === revision) setDraft(updated)
    } catch {
      // The host has switched conversations. That composer receives its own draft.
    }
  }, [context, state.scope])

  const send = () => {
    const text = input.current?.value ?? draft
    if (!state.canSubmit || !text.trim() || submitted.current || ime.isComposing() || voice.active()) return
    submitted.current = true
    setBusy(true)
    void act('send', text).finally(() => {
      submitted.current = false
      setBusy(false)
    })
  }
  const acceptsText = () => input.current !== null && input.current.disabled !== true

  useImperativeHandle(inputHandle, () => ({
    focus: (options) => {
      if (!acceptsText() || !input.current) return false
      if (options?.caretAtEnd) input.current.setSelectionRange(input.current.value.length, input.current.value.length)
      input.current.focus()
      return true
    },
    acceptsText,
    contains: (node) => input.current?.contains?.(node) === true,
    isComposing: ime.isComposing,
    insertTypedText: (text) => insertNativeChatPastedText(input.current, text),
    insertPastedText: (text) => insertNativeChatPastedText(input.current, text),
    insertAgentReferences: () => false,
    appendText: (text) => {
      const field = input.current
      if (!field || field.disabled) return
      field.setSelectionRange(field.value.length, field.value.length)
      field.insertText?.((field.value ? '\n\n' : '') + text)
    },
    handlePasteEvent(event) {
      if (event.defaultPrevented) return
      const text = event.clipboardData?.getData('text/plain')
      if (text && insertNativeChatPastedText(input.current, text)) event.preventDefault()
    },
    pasteFromClipboard() {
      void request<string>({ kind: 'clipboard' }).then(text => {
        if (text) insertNativeChatPastedText(input.current, text)
      }).catch(noop)
    },
    submit: send
  }))

  if (!mounted) return null
  const settings = <ExecutionPopover key={context} context={context} state={state}
    focusDraft={() => input.current?.focus()} />
  const controls = state.actions?.length ? <div className="flex flex-wrap items-center gap-2 px-4 py-2">
    {state.readOnly && <span className="flex-1 text-sm text-muted-foreground">{state.notice}</span>}
    {state.actions.map(action => <NativeChatActionButton key={action.value} label={action.label}
      onClick={() => void act(action.value)}>{action.label}</NativeChatActionButton>)}
  </div> : null
  if (state.readOnly) return controls
  return (
    <NativeChatComposerEditorOwner>
      {controls}
      <NativeChatRoomContext.Provider value={{ replies: settings, mentions: [], withFiles: false, unavailable: [] }}>
        <NativeChatComposerField
          draftScopeKey={editorScope} positionTarget={state.scope} textareaRef={input}
          draft={draft} disabled={false} hasPty canSend={state.canSubmit} placeholderHint={state.placeholder}
          autocomplete={autocomplete} mentionFiles={mentionFiles} activeSuggestion={0}
          notices={[
            ...(state.notice ? [{kind: 'host' as const, tone: 'muted' as const, key: 'pcr-context', text: state.notice}] : []),
            ...(voice.status ? [{kind: 'host' as const, tone: 'muted' as const, key: 'pcr-dictation', text: voice.status}] : [])
          ]}
          imageAttachments={noOptions}
          sendButtonDisabled={busy || !!voice.phase || (state.stopsRun && !hasDraft ? state.stopDisabled : !state.canSubmit || !hasDraft)}
          hasDraft={hasDraft} isWorking={state.stopsRun} isStopping={state.stopping}
          attachDisabled={false} dictationDisabled={busy || !state.scope} isDictating={!!voice.phase} isDictationHoldMode={false}
          imeEnterGesture={ime} onDraftChange={updateDraft}
          onTextareaSelect={(field) => publishDraft(field.value, field)}
          onImeSettled={(field) => { updateDraft(field.value, field); voice.insertResult() }}
          onKeyDown={(event) => {
            if (event.defaultPrevented || ime.isComposing() || ime.ownsKeyDown(event)) return
            if (event.key === 'Escape' && voice.active()) {
              event.preventDefault()
              voice.cancel()
            } else if (event.key === 'Enter' && !event.shiftKey && !event.altKey && !event.ctrlKey) {
              event.preventDefault()
              send()
            } else if (event.ctrlKey && (event.key === 'p' || event.key === 'n')) {
              event.preventDefault()
              void act(event.key === 'p' ? 'previous' : 'next')
            }
          }}
          onPaste={noop} pickerListboxId="pcr-composer-picker"
          onChoosePickerItem={noop} onRetrySkills={noop} onChooseMentionFile={noop}
          onRemoveImageAttachment={noop} onAttach={() => void act('attachment')}
          onDictationToggle={() => {
            if (voice.phase === 'transcribing' || voice.phase === 'preparingLanguage') voice.cancel()
            else if (voice.active()) void voice.finish()
            else void voice.start()
          }} onDictationHoldStart={() => void voice.start()} onDictationHoldEnd={() => void voice.finish()}
          onSend={send} onStop={() => { if (!voice.active()) void act('stop') }}
          sessionOptionsSurface={optionSurface} sessionOptionsSnapshot={state.options} agent="codex"
          workspaceFooter={state.workspace && <ComposerWorkspace workspace={state.workspace} continuationLabel={state.continuationLabel} />}
        />
      </NativeChatRoomContext.Provider>
    </NativeChatComposerEditorOwner>
  )
}
