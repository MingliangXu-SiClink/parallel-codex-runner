import { createContext, useContext, type ComponentProps } from 'react'
import { NativeChatExpandable as Expandable } from '@upstream/components/native-chat/messages/disclosure/NativeChatExpandable'
import { useNativeChatDisclosure as useDisclosure } from '@upstream/components/native-chat/messages/disclosure/native-chat-disclosure-store'

export const WorkPreferenceRevision = createContext(0)
export const OperationVisible = createContext(true)

// Collapsible keeps children mounted throughout its closing animation. Stop
// reading immediately, even if WebKit pauses that animation in a hidden window.
export function NativeChatExpandable(props: ComponentProps<typeof Expandable>) {
  const parentOpen = useContext(OperationVisible)
  return <OperationVisible.Provider value={parentOpen && props.open}>
    <Expandable {...props} />
  </OperationVisible.Provider>
}

// Orca keys a group by its boolean default. Cycling off and back on would
// revive a stale manual collapse. Scope only group overrides to this change,
// keeping open tool details, scroll position and the composer mounted.
export function useNativeChatDisclosure(key: string | undefined, initialOpen: boolean) {
  const revision = useContext(WorkPreferenceRevision)
  return useDisclosure(key === undefined ? undefined : `${revision}:${key}`, initialOpen)
}
