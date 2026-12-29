import { FileText, GitCompareArrows, X } from 'lucide-react'
import { send, type WorkbenchState } from './workbench-state'

// The title belongs to the conversation. Branches live in the current turn.
export function WorkspaceTabBar({state}: {state: WorkbenchState}) {
  const { review, token, title } = state
  const zh = state.locale.startsWith('zh')
  const act = (action: string) => void send(token, action, {review:review?.id}).catch(()=>{})
  const ReviewIcon = review?.isDiff ? GitCompareArrows : FileText
  return <div role={review ? 'tablist' : undefined} className="flex h-screen min-w-0 items-center gap-2 px-4">
    <button type="button" role={review ? 'tab' : undefined} data-tab-id="conversation"
      aria-selected={review ? !review.visible : undefined} title={title}
      className="min-w-0 truncate rounded-md px-1.5 py-1 text-left text-sm font-semibold aria-[selected=false]:text-muted-foreground"
      onClick={() => { if (review?.visible) act('showConversation') }}
      onDoubleClick={() => act('rename')}>{title}</button>
    {review && <div className="flex min-w-0 max-w-[52%] items-center gap-1 rounded-md bg-foreground/5 px-1">
      <button type="button" role="tab" aria-selected={review.visible} data-tab-id={'review-'+review.id} title={review.detail}
        className="flex min-w-0 items-center gap-1.5 px-1.5 py-1 text-xs text-muted-foreground aria-selected:text-foreground"
        onClick={() => act('showReview')}>
        <ReviewIcon className="size-3.5 shrink-0"/><span className="truncate">{review.title}</span>
      </button>
      <button type="button" className="rounded p-1 hover:bg-foreground/10"
        aria-label={zh?'关闭预览':'Close preview'} onClick={() => act('closeReview')}><X className="size-3"/></button>
    </div>}
  </div>
}
