import {
  nativeChatTextAppended as appended,
  receiveNativeChatText as receive,
  startNativeChatTextReveal as start
} from '@upstream-shared/native-chat/transcript/row-content/native-chat-text-reveal'

export * from '@upstream-shared/native-chat/transcript/row-content/native-chat-text-reveal'

// A newly mounted row can arrive in a second page after navigation. Its first
// payload is already readable history. Keep Orca's frame clock for subsequent
// additions and preserve the progress of an interrupted reveal on remount.
export const startNativeChatTextReveal: typeof start = (
  text, streaming, remembered, _begun, now, revealMs
) => start(text, streaming, remembered, false, now, revealMs)

// TranscriptFormatter.coalescedVisibleConversation joins adjacent complete
// outputs with a blank line while retaining the first message ID. Replaying
// that join as a typing animation delays every switch to an active Agent.
function beginsBlock(before: string, after: string) {
  return !before || after.startsWith('\n\n', before.length)
}

export const nativeChatTextAppended: typeof appended = (previous, text) =>
  !beginsBlock(previous.source, text) && appended(previous, text)

export const receiveNativeChatText: typeof receive = (
  previous, text, streaming, reducedMotion, now, revealMs
) => receive(previous, text, streaming,
  reducedMotion || !streaming || beginsBlock(previous.source, text), now, revealMs)
