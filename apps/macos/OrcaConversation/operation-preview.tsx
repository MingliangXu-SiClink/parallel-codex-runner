import { useContext, useEffect, useMemo, useState } from 'react'
import { NativeChatToolOutput as OrcaToolOutput } from '@upstream/components/native-chat/tools/lines/NativeChatToolOutput'
import { NativeChatSearchResults } from '@upstream/components/native-chat/tools/lines/NativeChatToolAnnotations'
import { useNativeChatVisualOwner } from '@upstream/components/native-chat/media/visuals/native-chat-visual-owner'
import { Button } from '@upstream/components/ui/button'
import type { AgentJournalBoundedPayload } from '@upstream-shared/agent-session/journal/agent-session-journal-types'
import type { NativeChatToolResultBlock } from '@upstream-shared/native-chat/native-chat-types'
import { toolWebSearchResults, type NativeChatWebSearchResult } from '@upstream-shared/native-chat/tools/native-chat-tool-identity'
import { post, request } from './bridge'
import { OperationVisible } from './operation-disclosure'
import { useTranslate } from './translations'

type Result = NativeChatToolResultBlock & { pcrEventId?: number; pcrWebSearch?: boolean }

// Only Orca's open member detail mounts this component. The transcript itself carries no tool output.
export function NativeChatToolOutput({ body }: { body: Result }) {
  const owner = useNativeChatVisualOwner()
  const id = body.fullOutputItemId
  if (!owner || !id || body.pcrEventId === undefined) return <OrcaToolOutput body={body} />
  return <OperationPreview key={JSON.stringify([owner.sessionId, id, body.pcrEventId])}
    context={owner.sessionId} id={id} eventId={body.pcrEventId} body={body} />
}

function OperationPreview({ context, id, eventId, body }: {
  context: string; id: string; eventId: number; body: Result
}) {
  const t = useTranslate()
  const [preview, setPreview] = useState<AgentJournalBoundedPayload | null>()
  const [attempt, retry] = useState(0)
  const visible = useContext(OperationVisible)
  useEffect(() => {
    if (!visible) return
    let current = true
    setPreview(undefined)
    void request<AgentJournalBoundedPayload | null>({ kind: 'toolPreview', context, id, eventId })
      .then(payload => { if (current) setPreview(payload) }, () => { if (current) setPreview(null) })
    return () => {
      current = false
      post({ kind: 'toolClosed', context, id, eventId })
    }
  }, [visible, context, id, eventId, attempt])

  const content = useMemo(() => {
    if (!preview) return null
    let output = preview.head
    let results: NativeChatWebSearchResult[] = []
    if (body.pcrWebSearch && !preview.truncated && output) {
      try {
        const record = JSON.parse(output)
        if (Array.isArray(record?.results)) {
          results = toolWebSearchResults(record.results)
          output = record.results.length ? JSON.stringify(record.results) : ''
        } else if (record && typeof record === 'object' && !Array.isArray(record) &&
                   Object.keys(record).every(key => key === 'query')) {
          output = ''
        }
      } catch { /* Older hosts can return plain text. */ }
    }
    return { output, results }
  }, [preview, body.pcrWebSearch])
  // A new transcript snapshot may allocate a new block for the very same event.
  // Orca ties its full-output disclosure to object identity, so keep that body stable.
  const result = useMemo<NativeChatToolResultBlock | null>(() => content && ({
    type: 'tool-result', callId: id, output: content.output, isError: body.isError,
    ...(preview?.truncated ? { fullOutputItemId: JSON.stringify([id, eventId]) } : {})
  }), [content, id, eventId, body.isError, preview?.truncated])

  if (preview === undefined) return <span role="status" className="text-xs text-chat-foreground-faint">
    {t('pcr.tool.loading', 'Reading output…')}</span>
  if (!preview) return <div className="flex items-center gap-2 text-xs text-chat-foreground-faint">
    {t('components.native-chat.tool.fullOutputFailed', "Couldn't load the full output.")}
    <Button variant="ghost" size="xs" onClick={() => retry(value => value + 1)}>{t('pcr.tool.retry', 'Retry')}</Button>
  </div>
  return <>
    {content && content.results.length > 0 && <NativeChatSearchResults results={content.results} />}
    {result && (result.output || preview.truncated) ? <OrcaToolOutput body={result} /> : null}
  </>
}
