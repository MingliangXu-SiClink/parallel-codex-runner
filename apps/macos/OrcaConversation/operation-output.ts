import type { AgentJournalBoundedPayload } from '@upstream-shared/agent-session/journal/agent-session-journal-types'
import { request } from './bridge'

export async function supportsStructuredAgentSessionItemDetail() {
  return true
}

export async function readStructuredAgentSessionItem(_owner: unknown, context: string, itemId: string) {
  let id = itemId
  let eventId: number | undefined
  if (itemId.startsWith('[')) {
    try {
      const reference = JSON.parse(itemId)
      if (Array.isArray(reference) && typeof reference[0] === 'string' && Number.isSafeInteger(reference[1])) {
        [id, eventId] = reference
      }
    } catch { /* Plain journal IDs may contain brackets. */ }
  }
  const output = await request<AgentJournalBoundedPayload | null>({ kind: 'toolOutput', context, id, eventId })
  return output ? { itemId, body: { kind: 'tool-call' as const, output } } : null
}
