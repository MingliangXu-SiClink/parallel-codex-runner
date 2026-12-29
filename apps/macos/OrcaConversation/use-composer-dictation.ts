import { useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { toast } from 'sonner'
import type { NativeChatComposerInput } from '@upstream/components/native-chat/composer/editor/native-chat-composer-input'
import { dictationSeparators } from '@upstream-shared/speech/dictation/dictation-transcript-spacing'
import { request } from './bridge'
import { useTranslate } from './translations'

type Phase = 'starting' | 'listening' | 'transcribing' | 'preparingLanguage'

export function useComposerDictation(context: string, scope: string, readOnly: boolean,
  input: RefObject<NativeChatComposerInput | null>, isComposing: () => boolean) {
  const t = useTranslate()
  const current = useRef<{
    id: string; phase: Phase; initial: string; start: number; end: number; result?: string
  } | null>(null)
  const [phase, setPhase] = useState<Phase | null>(null)
  const feedback = useRef<ReturnType<typeof toast> | null>(null)
  const command = <T,>(session: string, action: 'start' | 'finish' | 'cancel') =>
    request<T>({ kind: 'dictation', context, scope, session, action })

  function clear() {
    current.current = null
    setPhase(null)
  }
  function dismissFeedback() {
    if (feedback.current === null) return
    toast.dismiss(feedback.current)
    feedback.current = null
  }
  function cancel() {
    const session = current.current
    if (session) void command(session.id, 'cancel').catch(() => {})
    clear()
  }
  function fail(session: string, cause: unknown) {
    if (current.current?.id !== session) return
    clear()
    feedback.current = toast.error(cause instanceof Error ? cause.message : String(cause))
  }
  function insertResult() {
    const session = current.current
    const field = input.current
    if (!session?.result || !field?.insertText || field.disabled || isComposing()) return
    field.focus()
    if (field.value === session.initial) field.setSelectionRange(session.start, session.end)
    const start = field.selectionStart ?? field.value.length
    const end = field.selectionEnd ?? start
    const {leading, trailing} = dictationSeparators(field.value.slice(0, start), session.result, field.value.slice(end))
    field.insertText(leading + session.result + trailing)
    clear()
  }
  async function finish() {
    const session = current.current
    if (!session) return
    if (session.phase === 'starting') { cancel(); return }
    if (session.phase !== 'listening') return
    session.phase = 'transcribing'
    setPhase(session.phase)
    try {
      const text = await command<string | null>(session.id, 'finish')
      if (current.current !== session) return
      if (!text) {
        clear()
        // A cancelled capture returns null. Only a finished recording can report silence.
        if (text === '') {
          feedback.current = toast.message(t('auto.components.dictation.DictationController.5d2c3e7ae3', 'No speech detected.'))
        }
        return
      }
      session.result = text.replace(/[ \t\u3000]+(?=[，。！？、；：）】》」』])/gu, '')
      insertResult()
    } catch (cause) { fail(session.id, cause) }
  }
  async function start() {
    const field = input.current
    if (current.current || readOnly || !field || field.disabled || isComposing()) return
    field.focus()
    // The same draft can reopen in a fresh WebKit process while an old permission reply is pending.
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), word => word.toString(16).padStart(8, '0')).join('')
    const session = {id, phase: 'starting' as Phase, initial: field.value,
      start: field.selectionStart ?? field.value.length, end: field.selectionEnd ?? field.value.length}
    current.current = session
    dismissFeedback()
    setPhase(session.phase)
    try {
      const started = await command<boolean | null>(session.id, 'start')
      if (current.current !== session) return
      if (!started) { clear(); return }
      session.phase = 'listening'
      setPhase(session.phase)
    } catch (cause) { fail(session.id, cause) }
  }

  useLayoutEffect(() => {
    setPhase(null)
    const event = (raw: Event) => {
      const detail = (raw as CustomEvent).detail
      const session = current.current
      if (!session || session.id !== detail?.session) return
      if (detail.event === 'cancelled') { clear(); return }
      if (detail.event === 'ended') void finish()
      if (detail.event === 'preparingLanguage') {
        session.phase = 'preparingLanguage'
        setPhase(session.phase)
      }
    }
    window.addEventListener('pcr-dictation', event)
    return () => {
      window.removeEventListener('pcr-dictation', event)
      dismissFeedback()
      const session = current.current
      current.current = null
      if (session) void command(session.id, 'cancel').catch(() => {})
    }
  }, [context, scope, readOnly])

  const status = phase === 'starting' ? t('pcr.voice.starting', 'Opening microphone…')
    : phase === 'listening' ? t('pcr.voice.listening', 'Listening…')
    : phase === 'preparingLanguage' ? t('pcr.voice.language', 'Preparing the dictation language…')
    : phase === 'transcribing' ? t('pcr.voice.transcribing', 'Transcribing…') : ''
  return { phase, status, start, finish, cancel, insertResult, active: () => !!current.current }
}
