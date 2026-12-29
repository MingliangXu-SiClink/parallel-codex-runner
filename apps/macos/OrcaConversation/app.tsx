import { post, type NativeCommand, type Snapshot } from './bridge'
import { useCallback, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { NativeChatSurface, NativeChatSurfaceFindBar } from '@upstream/components/native-chat/NativeChatSurface'
import { TooltipProvider } from '@upstream/components/ui/tooltip'
import { Toaster } from '@upstream/components/ui/sonner'
import { useNativeChatSurface } from '@upstream/components/native-chat/use-native-chat-surface'
import { NativeChatSubagentTranscripts } from '@upstream/components/native-chat/subagents/NativeChatSubagentTranscripts'
import { NativeChatContextClearFade } from '@upstream/components/native-chat/conversation/projection/NativeChatContextClearFade'
import { NativeChatLoadingCue } from '@upstream/components/native-chat/host-access/NativeChatLoadingCue'
import { NativeChatEmptyState } from '@upstream/components/native-chat/host-access/NativeChatEmptyState'
import { NativeChatVisualOwnerContext } from '@upstream/components/native-chat/media/visuals/native-chat-visual-owner'
import { NativeChatSelectionQuote } from '@upstream/components/native-chat/selection-quotes/NativeChatSelectionQuote'
import { NativeChatMarkdown } from '@upstream/components/native-chat/markdown/NativeChatMarkdown'
import { NativeChatCodeBlock } from '@upstream/components/native-chat/markdown/code/NativeChatCodeBlock'
import type { NativeChatMessageListHandle } from '@upstream/components/native-chat/messages/actions/use-native-chat-reveal-latest'
import type { NativeChatComposerHandle } from '@upstream/components/native-chat/composer/native-chat-composer-types'
import type { NativeChatLiveSession } from '@upstream/components/native-chat/session/terminal/read/native-chat-live-session-contract'
import { LocaleContext, setLocale } from './translations'
import { setAppearance } from './session-store'
import { linkActions } from './links'
import { AttachmentRevision, ImageContext } from './images'
import { PCRComposer } from './composer'
import { PCRQueue } from './queue'
import { targetBotLinkItem } from '@upstream/lib/agent-session/open/bot-link-item-target'
import { PCRQuestion, QuestionSelector } from './question'
import { AnswerProvider } from './answer-branches'
import { WorkPreferenceRevision } from './operation-disclosure'

const root = createRoot(document.getElementById('root')!, {
  onUncaughtError: (error) => {
    console.error('Orca conversation render failed', error)
    post({ kind: 'error' })
  }
})

let lastSnapshot: Snapshot | undefined
let workPreferenceRevision = 0
window.addEventListener('pcr-open-link-settings', () => {
  if (lastSnapshot) post({ kind: 'linkSettings', context: lastSnapshot.context })
})
let pendingCommand: NativeCommand | undefined
let handleCommand: ((command: NativeCommand) => void) | undefined

window.pcrInvoke = (command) => {
  if (handleCommand) handleCommand(command)
  else pendingCommand = command
}

window.pcrPresent = (update) => {
  const previous = lastSnapshot?.context === update.context ? lastSnapshot : undefined
  const messages = update.messages?.map((message, index) => ({
    ...message,
    // PCR publishes authoritative row order. Orca's journal position carries
    // that order without assigning display timestamps to older PCR messages.
    journalPosition: { sequence: index + 1, index: 0 }
  })) ?? previous?.messages ?? []
  present({ ...update, messages }, previous)
}

// Streaming ticks change only the newest rows. The host sends those rows with
// the resulting length so unchanged rows keep their identity and are neither
// re-encoded nor re-bridged. The metadata is a complete publication, exactly
// as for pcrPresent: an omitted optional field means it was cleared. Returns
// false when the delta cannot apply, and the host then resends a snapshot.
window.pcrPatchMessages = ({ messagesPatch, ...update }) => {
  const previous = lastSnapshot?.context === update.context ? lastSnapshot : undefined
  if (!previous) return false
  let messages = previous.messages
  if (messagesPatch) {
    const { trimCount, upserts } = messagesPatch
    if (!Number.isInteger(trimCount) || trimCount < 0) return false
    messages = messages.slice(0, trimCount)
    for (const { index, message } of upserts) {
      if (!Number.isInteger(index) || index < 0 || index >= trimCount || index > messages.length) return false
      messages[index] = {
        ...(message as Snapshot['messages'][number]),
        journalPosition: { sequence: index + 1, index: 0 }
      }
    }
    if (messages.length !== trimCount) return false
  }
  present({ ...update, messages }, previous)
  return true
}

function present(snapshot: Snapshot, previous: Snapshot | undefined) {
  if (!previous) handleCommand = undefined
  if (snapshot.answerOnly !== previous?.answerOnly) {
    document.documentElement.classList.toggle('pcr-comparison', !!snapshot.answerOnly)
  }
  if (previous && previous.expandWork !== snapshot.expandWork) workPreferenceRevision++
  lastSnapshot = snapshot
  setLocale(snapshot.language)
  setAppearance(snapshot.dark, snapshot.textScale, snapshot.chatAppearance)
  root.render(
    <LocaleContext.Provider value={snapshot.language}>
      <TooltipProvider>
        <ImageContext.Provider value={snapshot.context}>
          <AttachmentRevision.Provider value={snapshot.attachmentRevision ?? 0}>
            <WorkPreferenceRevision.Provider value={workPreferenceRevision}>
              <Conversation snapshot={snapshot} />
            </WorkPreferenceRevision.Provider>
          </AttachmentRevision.Provider>
        </ImageContext.Provider>
      </TooltipProvider>
    </LocaleContext.Provider>
  )
}

function Conversation({ snapshot }: { snapshot: Snapshot }) {
  const transcriptRef = useRef<NativeChatMessageListHandle>(null)
  const composerRef = useRef<NativeChatComposerHandle>(null)
  const answerInputRef = useRef<HTMLTextAreaElement>(null)
  const questions = snapshot.questions ?? []
  const [selectedQuestion, setSelectedQuestion] = useState('')
  const question = questions.find(item => item.id === selectedQuestion) ?? questions.find(item => item.blocking) ?? questions[0]
  const blocking = questions.some(item => item.blocking)
  const composerShown = snapshot.composer !== undefined && !blocking
  const surface = useNativeChatSurface({
    tabId: snapshot.context,
    sessionId: snapshot.context,
    isVisible: true,
    isFocusedGroup: true,
    composerRef,
    questionAnswerInputRef: answerInputRef,
    transcriptRef,
    fileLinkContext: null,
    menu: { showTerminalPaneActions: false },
    composerReady: composerShown,
    conversationShown: snapshot.messages.length > 0
  })
  const onLinkClick = useCallback(
    (event: MouseEvent<HTMLElement>, href: string | undefined) => {
      linkActions(event, href, snapshot.context, surface.requestLinkActions, snapshot.chatAppearance?.linkClick)
    }, [snapshot.context, snapshot.chatAppearance?.linkClick, surface.requestLinkActions]
  )
  useLayoutEffect(() => {
    if (snapshot.reveal) {
      // A workspace hit has an exact row. Leave it visible under the header
      // and keep its query ready if the reader opens in-chat find.
      if (surface.find.isOpen) surface.find.close()
      if (snapshot.search) surface.find.setQuery(snapshot.search.query)
      targetBotLinkItem(snapshot.context, snapshot.reveal.id)
    } else if (snapshot.search) {
      surface.find.open?.()
      surface.find.setQuery(snapshot.search.query)
    }
  }, [snapshot.context, snapshot.reveal?.request, snapshot.search?.request])
  const session: NativeChatLiveSession = useMemo(() => ({
    messages: snapshot.messages,
    agent: 'codex',
    sessionId: snapshot.context,
    status: snapshot.loading ? 'loading' : 'ready',
    readPhase: snapshot.loading ? 'loading' : 'ready',
    readCurrent: !snapshot.loading,
    hasMore: false,
    loadingEarlier: false,
    olderHistoryGeneration: 0,
    loadEarlier: async () => 'applied'
  }), [snapshot.context, snapshot.loading, snapshot.messages])
  const owner = useMemo(() => ({
    sessionId: snapshot.context,
    worktreeId: snapshot.context,
    target: { kind: 'local' as const }
  }), [snapshot.context])
  const settledTurns = useMemo(() => {
    const turn = session.messages.findLast(message => message.role === 'user')
    return turn && !snapshot.working && snapshot.workingStartedAt !== undefined &&
      snapshot.workedSeconds !== undefined
      ? new Map([[turn.id, { startedAt: snapshot.workingStartedAt, workedSeconds: snapshot.workedSeconds }]])
      : undefined
  }, [session.messages, snapshot.workedSeconds, snapshot.working, snapshot.workingStartedAt])

  useLayoutEffect(() => {
    handleCommand = (command) => {
      if (command === 'latest') {
        transcriptRef.current?.revealLatest(true)
      } else if (command === 'find') {
        surface.find.open?.()
      } else {
        const input = surface.find.inputRef.current
        if (input) {
          input.dispatchEvent(new KeyboardEvent('keydown', {
            key: 'Enter', shiftKey: command === 'findPrevious', bubbles: true
          }))
        } else {
          surface.find.open?.()
        }
      }
    }
    if (pendingCommand) {
      const command = pendingCommand
      pendingCommand = undefined
      handleCommand(command)
    }
    return () => { handleCommand = undefined }
  }, [surface.find, snapshot.context])

  useLayoutEffect(() => {
    const frame = requestAnimationFrame(() => {
      if (document.querySelector('[data-native-chat-window] [data-index]')) {
        post({ kind: 'frame', context: snapshot.context, generation: snapshot.generation })
      }
    })
    return () => cancelAnimationFrame(frame)
  }, [snapshot.context, snapshot.generation])

  // Comparison starts at the beginning of an answer. Keep the same document
  // renderer, file links and image actions without the live turn's auto-scroll.
  if (snapshot.answerOnly) {
    const message = session.messages[0]
    const block = message?.blocks[0]
    return <NativeChatSurface surface={{ ...surface, onLinkClick }} working={false}>
      <NativeChatVisualOwnerContext.Provider value={owner}>
        <article key={snapshot.context} data-pcr-message-id={message?.id} data-pcr-answer-reader
          data-native-chat-scroll tabIndex={0}
          className="scrollbar-sleek min-h-0 flex-1 overflow-y-auto overscroll-contain px-[18px] pt-2 pb-6 select-text text-sm leading-relaxed text-chat-foreground focus:outline-none">
          {block?.type === 'text' && <NativeChatMarkdown rowKey={message.id} content={block.text}
            variant="document" className="text-sm" renderCodeBlock={NativeChatCodeBlock}
            visualMessageId={message.id} linkifyFilePaths />}
        </article>
      </NativeChatVisualOwnerContext.Provider>
      <NativeChatSurfaceFindBar surface={surface} isVisible />
    </NativeChatSurface>
  }

  return (
    <NativeChatSurface surface={{ ...surface, onLinkClick }} working={snapshot.working}>
      <div className="relative flex min-h-0 flex-1 flex-col">
        <AnswerProvider snapshot={snapshot} composer={composerRef}>
        <NativeChatContextClearFade clearing={false} overlay={<NativeChatSurfaceFindBar surface={surface} isVisible />}>
          {session.messages.length === 0 ? (
            snapshot.loading ? <NativeChatLoadingCue /> : <NativeChatEmptyState kind="empty" agent="codex" />
          ) : (
            <NativeChatVisualOwnerContext.Provider value={owner}>
              <NativeChatSubagentTranscripts key={snapshot.context} paneKey={snapshot.context} find={surface.find}
                ref={transcriptRef} session={session} isWorking={snapshot.working} expandSignal={snapshot.expandWork}
                workingStartedAt={snapshot.workingStartedAt} settledTurns={settledTurns}
                turnActivity={snapshot.activity ? { kind: 'description', text: snapshot.activity } : null}
                stopping={snapshot.composer?.stopping}
                awaitingInput={blocking ? 'shown' : null}
                runtimeContext={null}
              />
            </NativeChatVisualOwnerContext.Provider>
          )}
        </NativeChatContextClearFade>
        </AnswerProvider>
        {/* Contain the toast's slide animation and hover target above the composer. */}
        <div className="pointer-events-none absolute inset-0 contain-paint">
          <Toaster className="toaster group pointer-events-auto" offset="1rem" mobileOffset="1rem"
            closeButton toastOptions={{ className: 'font-sans text-sm' }} />
        </div>
      </div>
      <NativeChatSelectionQuote rootRef={surface.rootRef} composerRef={composerRef}
        enabled={composerShown} />
      {snapshot.queue ? (
        <PCRQueue key={snapshot.queue.scope} context={snapshot.context} state={snapshot.queue}
          focusComposer={() => { composerRef.current?.focus() }} />
      ) : null}
      {questions.length > 1 && question && (
        <QuestionSelector questions={questions} current={question.id} onSelect={setSelectedQuestion} />
      )}
      {question ? (
        <PCRQuestion key={question.id} state={question}
          context={snapshot.context} answerInputRef={answerInputRef} />
      ) : null}
      {snapshot.composer && composerShown ? (
        <PCRComposer key={snapshot.composer.scope} state={snapshot.composer}
          context={snapshot.context} inputHandle={composerRef} />
      ) : null}
    </NativeChatSurface>
  )
}

post({ kind: 'ready' })
