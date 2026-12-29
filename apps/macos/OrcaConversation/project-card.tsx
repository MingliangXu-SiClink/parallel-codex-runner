import { useState, type KeyboardEvent, type ReactNode } from 'react'
import { Pin } from 'lucide-react'
import { DEFAULT_WORKSPACE_CARD_TEMPLATE } from '@upstream/components/sidebar/workspace-card/template/default-workspace-card'
import { compileCardTemplate, cardElement, type CardElementRegistry } from '@upstream/components/sidebar/workspace-card/template/card-template-compiler'
import { Row, Stack } from '@upstream/components/sidebar/workspace-card/template/card-primitives'
import { getWorktreeCardFrameGeometry } from '@upstream/components/sidebar/workspace-card/surface/worktree-card-frame-geometry'
import { getFolderWorkspaceRowGeometry } from '@upstream/components/sidebar/worktree-list/rows/indentation'
import { WorktreeTitleInlineRename } from '@upstream/components/sidebar/workspace-card/identity/WorktreeTitleInlineRename'
import { WorktreeCardTitleTime } from '@upstream/components/sidebar/workspace-card/slots/WorktreeCardSlot'
import { AgentStateDot } from '@upstream/components/agent/status/AgentStateDot'
import { ProjectHeaderActions } from '@upstream/components/sidebar/worktree-list/rows/ProjectHeaderActions'
import type { CardTemplateNode } from '@upstream-shared/workspace-cards/card-template-schema'
import sidebarStyles from '@pcr/sidebar-styles'
import type { SidebarRow } from './workbench-state'

type Card = {
  chat: SidebarRow; active: boolean; startRename: boolean; clearRename: () => void
  rename: (title:string) => Promise<void>; editing: (value:boolean) => void
}

const part = cardElement<Card>
const elements: CardElementRegistry<Card> = {
  Row, Stack,
  Title: part(['dimWhenRead','tooltip'], (_p,_children,c) => <WorktreeTitleInlineRename
    displayName={c.chat.title} dimReadTitle={!c.active} className="text-[13px] leading-5" editingClassName="flex-1"
    onEditingChange={c.editing} onRename={c.rename} beginEditing={c.startRename} onBeginEditingConsumed={c.clearRename}/>),
  TitleStatus: part([], (_p,_children,{chat}) => {
    const at = Date.parse(chat.updated ?? '')
    return <span className="group-hover:invisible group-focus-within:invisible"><WorktreeCardTitleTime
      exceptions={[]} at={Number.isFinite(at) ? at : null} now={Date.now()}/></span>
  }),
  StatusLane: part(['unreadAction'], (_p,_children,{chat}) =>
    <span className="flex h-5 w-4 shrink-0 items-center justify-center" title={chat.status}>
      {chat.pinned ? <Pin className="size-3"/> : <AgentStateDot state={chat.signal ?? 'idle'} title={null} size="sm"/>}
    </span>),

}

// Keep the pinned template's definitions, conditions, geometry and slot order.
// Git, ports and issue-tracker elements do not have data or actions in PCR.
function projectNode(node: CardTemplateNode): CardTemplateNode | undefined {
  if (!(node.el in elements) && !(node.el in DEFAULT_WORKSPACE_CARD_TEMPLATE.defs!)) return undefined
  return { ...node, children: node.children?.flatMap(child => projectNode(child) ?? []) }
}
const template = compileCardTemplate({
  ...DEFAULT_WORKSPACE_CARD_TEMPLATE,
  // PCR has no repository details popover. Keep the title in its original
  // identity block while editing so the input retains focus and IME state.
  vars: {...DEFAULT_WORKSPACE_CARD_TEMPLATE.vars, hoverDetails:'false'},
  defs: Object.fromEntries(Object.entries(DEFAULT_WORKSPACE_CARD_TEMPLATE.defs!).map(([name,node]) => [name,projectNode(node)!])),
  root: projectNode(DEFAULT_WORKSPACE_CARD_TEMPLATE.root)!
}, elements)
const row = getFolderWorkspaceRowGeometry({experimentalNewWorktreeCardStyle:true, isFolderBackedWorkspaceChild:true,
  isGrouped:true, groupDepth:0, lineageDepth:0})

export function ProjectCard({chat,active,startRename,clearRename,rename,open,prefetch,menu}: {
  chat: SidebarRow; active: boolean; startRename: boolean; clearRename: () => void; rename: (title:string) => Promise<void>
  open: () => void; prefetch: () => void; menu: ReactNode
}) {
  const [editing,setEditing] = useState(false)
  const context = {chat, active, startRename, clearRename, rename, editing:setEditing}
  const geometry = getWorktreeCardFrameGeometry({flushSurface:true, contentIndent:row.cardContentIndent,statusLane:true})
  const {content,frame} = template.render({
    options:{style:'new',detailsRow:false,show:{status:true,inlineAgents:false}},
    ws:{kind:'folder',title:chat.title,name:chat.title,isRenaming:editing},
    place:{isActive:active,hideRepoBadge:true}, git:{}, host:{}, links:{count:0}, ports:{count:0}, provenance:{}, lineage:{}
  },context, () => geometry.parentContentMarginLeft < 0 ? {style:{marginLeft:geometry.parentContentMarginLeft}} : undefined)
  const press = (event: KeyboardEvent<HTMLElement>) => {
    if (event.target !== event.currentTarget || editing || (event.key !== 'Enter' && event.key !== ' ')) return
    event.preventDefault(); open()
  }
  return <div style={{paddingLeft:row.surfaceInset}}>
    <div data-worktree-card-surface="true"
      data-worktree-card-active={active ? 'primary' : undefined} onMouseEnter={prefetch}
      style={geometry.cardStyle}
      className={sidebarStyles.card+' group flex w-[calc(100%-0.25rem)] flex-col '+(frame.singleLine?'py-2 ':'pt-1.25 pb-1.5 ')+
        (!active?'worktree-sidebar-card-hover ':'')+(editing?'!border-transparent !bg-transparent !shadow-none':'')}>
      <div role="button" tabIndex={0} data-chat={chat.id} title={[chat.title,chat.detail,chat.model,chat.status].filter(Boolean).join('\n')} aria-label={chat.title} aria-current={active ? 'page' : undefined}
        onClick={() => { if (!editing) open() }} onKeyDown={press}>
        {content}
      </div>
      <ProjectHeaderActions>{menu}</ProjectHeaderActions>
    </div>
  </div>
}
