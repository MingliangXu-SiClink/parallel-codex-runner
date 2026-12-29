import { useEffect, useLayoutEffect, useRef, useState, type DragEvent, type KeyboardEvent, type ReactNode } from 'react'
import { ChevronsDownUp, ChevronDown, Folder, ListFilter, Monitor, MoreHorizontal, Plus, Search, Settings, X } from 'lucide-react'
import sidebarStyles from '@pcr/sidebar-styles'
import { ProjectCard } from './project-card'
import { SidebarSectionHeader } from '@upstream/components/sidebar/SidebarSectionHeader'
import { SidebarContentViewport } from '@upstream/components/sidebar/SidebarContentViewport'
import { ProjectHeaderActions } from '@upstream/components/sidebar/worktree-list/rows/ProjectHeaderActions'
import { REPO_HEADER_ACTION_BUTTON_CLASS } from '@upstream/components/sidebar/worktree-list/rows/repo-header-action-button-class'
import { getProjectGroupHeaderPaddingLeft } from '@upstream/components/sidebar/worktree-list/rows/indentation'
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuSeparator, ContextMenuTrigger } from '@upstream/components/ui/context-menu'
import { Button } from '@upstream/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@upstream/components/ui/tooltip'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@upstream/components/ui/dropdown-menu'
import { send, type SidebarRow, type WorkbenchState } from './workbench-state'

type Action = { label: string; run: () => void; disabled?: boolean; destructive?: boolean; separate?: boolean }

function RowMenu({ actions, children, label }: { actions: Action[]; children?: ReactNode; label?: string }) {
  if (children) return <ContextMenu><ContextMenuTrigger asChild>{children}</ContextMenuTrigger>
    <ContextMenuContent>{actions.map(item => <MenuEntry key={item.label} item={item} context />)}</ContextMenuContent>
  </ContextMenu>
  return <DropdownMenu><DropdownMenuTrigger className={REPO_HEADER_ACTION_BUTTON_CLASS + ' grid place-items-center'} aria-label={label}>
    <MoreHorizontal className="size-3.5" /></DropdownMenuTrigger>
    <DropdownMenuContent align="end">{actions.map(item => <MenuEntry key={item.label} item={item} />)}</DropdownMenuContent>
  </DropdownMenu>
}
function MenuEntry({item, context}: {item: Action; context?: boolean}) {
  const Item = context ? ContextMenuItem : DropdownMenuItem
  const Divider = context ? ContextMenuSeparator : DropdownMenuSeparator
  return <>{item.separate && <Divider />}<Item disabled={item.disabled} variant={item.destructive ? 'destructive' : 'default'}
    onSelect={item.run}>{item.label}</Item></>
}

export function ProjectSidebar({state}: {state: WorkbenchState}) {
  const sidebar = state.sidebar!
  const t = (zh: string, en: string) => state.locale.startsWith('zh') ? zh : en
  const [sectionOpen, setSectionOpen] = useState(true)
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [branches,setBranches] = useState<Record<string, {loading:boolean; error?:string; rows?:SidebarRow[]}>>({})
  const branchReads = useRef(new Set<string>())
  const history = useRef(new Map<string, SidebarRow[]>())
  const [showAll, setShowAll] = useState<Set<string>>(new Set())
  const [renameID, setRenameID] = useState<string | null>(null)
  const [search, setSearch] = useState(false)
  const [draft, setDraft] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const [error, setError] = useState('')
  const [drop, setDrop] = useState<{id: string; after: boolean} | null>(null)
  const dragging = useRef<string | null>(null)
  const selected = sidebar.selectedProject
  const projects = sidebar.projects
  const dispatch = (action: string, values: Record<string, unknown> = {}) => {
    void send(state.token, action, values).catch(reason => {
      if (!String(reason).includes('View changed')) setError(String(reason))
    })
  }
  useLayoutEffect(() => {
    if (selected) {
      setExpanded(old => new Set(old).add(selected))
      setSectionOpen(true)
    }
    setDraft(''); setError(''); setRenameID(null)
  }, [selected])
  useLayoutEffect(() => {
    if (selected && !sidebar.query && !draft) history.current.set(selected, sidebar.chats)
    const valid = new Set(projects.map(row => row.id))
    for (const id of history.current.keys()) if (!valid.has(id)) history.current.delete(id)
  }, [selected, sidebar.chats, projects, sidebar.query, draft])
  useEffect(() => {
    if (sidebar.searchRequest > 0) { setSearch(true); input.current?.focus() }
  }, [sidebar.searchRequest])
  useEffect(() => { if (search) input.current?.focus() }, [search])
  useEffect(() => {
    if (draft.trim() === sidebar.query) return
    const timer = setTimeout(() => dispatch('search', {query: draft}), 120)
    return () => clearTimeout(timer)
  }, [draft, sidebar.query, state.token])
  const closeSearch = () => { setSearch(false); setDraft(''); dispatch('search', {query: ''}) }
  async function readProject(id: string) {
    if (branchReads.current.has(id)) return
    branchReads.current.add(id)
    setBranches(old => ({...old,[id]:{...old[id],loading:true,error:undefined}}))
    try {
      const rows = await send<SidebarRow[]>(state.token,'projectChildren',{project:id})
      history.current.set(id,rows)
      setBranches(old => ({...old,[id]:{loading:false,rows}}))
    } catch (reason) {
      setBranches(old => ({...old,[id]:{...old[id],loading:false,error:String(reason)}}))
    } finally { branchReads.current.delete(id) }
  }
  const toggleProject = (id: string) => {
    if (expanded.has(id)) setExpanded(old => { const next = new Set(old); next.delete(id); return next })
    else {
      setExpanded(old => new Set(old).add(id))
      if (id !== selected) void readProject(id)
    }
  }
  function navigate(event: KeyboardEvent<HTMLElement>) {
    const row = (event.target as HTMLElement).closest<HTMLElement>('button[data-project-title], [data-chat]')
    if (!row || row !== event.target || event.altKey || event.metaKey || event.ctrlKey) return
    const rows = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('button[data-project-title], [data-chat]'))
    const i = rows.indexOf(row)
    const project = row.dataset.projectTitle
    let next: HTMLElement | undefined
    switch (event.key) {
      case 'ArrowUp': next = rows[Math.max(0, i - 1)]; break
      case 'ArrowDown': next = rows[Math.min(rows.length - 1, i + 1)]; break
      case 'Home': next = rows[0]; break
      case 'End': next = rows.at(-1); break
      case 'ArrowRight':
        if (!project) return
        if (!expanded.has(project)) toggleProject(project)
        else next = rows[i + 1]
        break
      case 'ArrowLeft':
        if (project && expanded.has(project)) toggleProject(project)
        else next = rows.slice(0, i).reverse().find(item => item.dataset.projectTitle !== undefined)
        break
      default: return
    }
    event.preventDefault()
    next?.focus()
  }
  function move(event: DragEvent, target: string, commit: boolean) {
    const source = dragging.current
    if (!source || source === target) return
    event.preventDefault()
    const rect = event.currentTarget.getBoundingClientRect()
    const after = event.clientY >= rect.top + rect.height / 2
    if (commit) {
      dispatch('move', {project: source, target, after}); setDrop(null); dragging.current = null
    } else setDrop({id: target, after})
  }
  const iconButton = REPO_HEADER_ACTION_BUTTON_CLASS + ' grid place-items-center'
  const note = 'px-3 py-1.5 text-xs text-muted-foreground'
  return <div className="flex h-screen w-full overflow-hidden bg-worktree-sidebar text-worktree-sidebar-foreground"
    style={{fontSize: 13 * state.textScale}}>
    <section className="flex min-w-0 flex-1 flex-col" onKeyDown={navigate} aria-label={t('工作区','Workspaces')}>
      <nav aria-label={t('导航','Navigation')} className="flex flex-col gap-0.5 px-2 pt-2 pb-1">
        <button type="button" aria-label={t('搜索工作区和对话','Jump to workspace or chat')} onClick={() => dispatch('jump')} className={sidebarStyles.search}>
          <Search className="size-4 shrink-0 text-worktree-sidebar-foreground/30" strokeWidth={1.75}/>
          <span className="flex-1">{t('搜索对话','Search chats')}</span>
          <kbd className="hidden text-[9px] group-hover:inline group-focus-visible:inline">⌘J</kbd>
        </button>
      </nav>
      {search && <div className="mx-2 mt-2 flex h-7 items-center gap-1 rounded-md border border-worktree-sidebar-ring px-2">
        <input ref={input} value={draft} aria-label={t('搜索对话','Search conversations')} placeholder={t('搜索对话','Search conversations')}
          className="min-w-0 flex-1 bg-transparent text-xs outline-none" onChange={e => setDraft(e.target.value)}
          onKeyDown={e => { if(e.key === 'Escape') {e.stopPropagation(); closeSearch()} }} />
        <button onClick={closeSearch} aria-label={t('关闭搜索','Close search')}><X className="size-3"/></button>
      </div>}
      <SidebarSectionHeader title={t('工作区','Workspaces')} sectionId="projects" fold={{collapsed: !sectionOpen,
        label: sectionOpen ? t('折叠项目','Collapse projects') : t('展开项目','Expand projects'), onToggle: () => setSectionOpen(!sectionOpen)}}
        actions={<><button type="button" className={iconButton} aria-label={t('搜索当前工作区的对话','Search conversations')}
          aria-expanded={search} title={t('筛选对话','Filter conversations')} onClick={() => search ? closeSearch() : setSearch(true)}>
          <ListFilter className="size-3.5"/></button><button type="button" className={iconButton} aria-label={t('折叠所有项目','Collapse all projects')}
          title={t('折叠所有项目','Collapse all projects')} disabled={!expanded.size} onClick={() => setExpanded(new Set())}><ChevronsDownUp className="size-3.5"/></button>
          <button type="button" className={iconButton} disabled={!sidebar.canAdd} aria-label={t('添加工作区','Add workspace')}
            title={t('添加工作区','Add workspace')} onClick={() => dispatch('add')}><Plus className="size-4"/></button></>}/>
      <SidebarContentViewport>{sectionOpen && <>
        {sidebar.projectsNotice && <p className={note}>{sidebar.projectsNotice}</p>}
        {projects.map((project, index) => {
          const id = project.id, open = expanded.has(id), current = selected === id
          const act = (action: string, values: Record<string,unknown> = {}) => dispatch(action,{project:id,...values})
          const create = t('新建对话','New conversation')
          const actions: Action[] = [
            {label:create, disabled:current && !sidebar.canCreate, run:() => act('new')},
            {label:t('从 Codex 导入对话…','Import Codex conversations…'), disabled:!sidebar.canImport, run:() => act('import')},
            {label:t('上移','Move up'), separate:true, disabled:index === 0, run:() => act('move',{target:projects[index-1].id,after:false})},
            {label:t('下移','Move down'), disabled:index === projects.length-1, run:() => act('move',{target:projects[index+1].id,after:true})},
            {label:t('移除工作区…','Remove workspace…'), separate:true, destructive:true, run:() => act('remove')}
          ]
          const branch = current ? undefined : branches[id]
          const entries = current ? sidebar.chats : history.current.get(id) ?? branch?.rows ?? []
          const chats = [...entries.filter(x=>x.pinned), ...entries.filter(x=>!x.pinned)]
          const visible = showAll.has(id) ? chats : chats.filter((chat, i) => i < 8 || (current && chat.id === sidebar.selectedChat))
          const mark = drop?.id === id ? (drop.after ? 'border-b-2 border-worktree-sidebar-ring' : 'border-t-2 border-worktree-sidebar-ring') : ''
          return <div key={id} className="min-w-0 px-1 pb-1">
            <RowMenu actions={actions}><div className={'group relative flex h-7 w-full items-center gap-1.5 pr-2 text-left transition-all '+mark}
              style={{paddingLeft:getProjectGroupHeaderPaddingLeft(0)}} draggable data-project={id} onDragStart={e => {
                dragging.current=id; e.dataTransfer.setData('text/plain',id); e.dataTransfer.effectAllowed='move'
              }} onDragEnd={() => {dragging.current=null;setDrop(null)}} onDragOver={e => move(e,id,false)} onDrop={e => move(e,id,true)}>
              <button type="button" aria-label={(open?t('折叠','Collapse'):t('展开','Expand'))+' '+project.title} aria-expanded={open}
                onClick={() => toggleProject(id)} className="grid size-4 shrink-0 place-items-center text-muted-foreground">
                <Folder className="size-3.5 group-hover:hidden group-focus-within:hidden" strokeWidth={1.6}/>
                <ChevronDown className={'hidden size-3.5 transition-transform group-hover:block group-focus-within:block '+(!open?'-rotate-90':'')}/></button>
              <button type="button" data-project-title={id} aria-expanded={open} title={[project.detail, project.status].filter(Boolean).join('\n')} onClick={() => {
                if (current) toggleProject(id)
                else {setExpanded(old => new Set(old).add(id)); act('project')}
              }} className="flex h-full min-w-0 flex-1 items-center gap-1.5 text-left" aria-current={current ? 'true' : undefined}>
                <span className="truncate text-[0.8125rem] font-medium leading-4">{project.title}</span>
                {project.busy && <span aria-label={project.status} className="size-1.5 shrink-0 rounded-full bg-sky-500"/>}
              </button>
              <ProjectHeaderActions><RowMenu actions={actions} label={project.title+' · '+t('项目操作','Project actions')}/>
                <button type="button" className={iconButton} aria-label={project.title+' · '+create} title={create}
                  disabled={current && !sidebar.canCreate} onClick={() => act('new')}><Plus className="size-3.5"/></button></ProjectHeaderActions>
            </div></RowMenu>
            {open && <div role="group" aria-label={project.title}>
              {branch?.loading && !entries.length && <p className={note} role="status">{t('正在加载对话','Loading conversations')}</p>}
              {branch?.error && <button className={note} title={branch.error} onClick={() => void readProject(id)}>{t('读取失败，重试','Could not load. Retry')}</button>}
              {!current && branch?.rows && !branch.loading && !branch.error && !entries.length && <p className={note}>{t('还没有对话','No conversations yet')}</p>}
              {current && sidebar.chatsNotice && <p className={note}>{sidebar.chatsNotice}</p>}
              {visible.map(chat => {
                const active = current && sidebar.selectedChat === chat.id
                const chatAction = (action:string) => act(action,{id:chat.id})
                const menu: Action[] = [{label:t('重命名','Rename'),run:()=>setRenameID(JSON.stringify([id,chat.id]))},
                  {label:chat.pinned?t('取消固定','Unpin'):t('固定对话','Pin conversation'),run:()=>chatAction('pin')},
                  {label:t('删除对话…','Delete conversation…'),separate:true,destructive:true,run:()=>chatAction('delete')}]
                return <RowMenu key={chat.id} actions={menu}><div>
                  <ProjectCard chat={chat} active={active} open={()=>chatAction('chat')} prefetch={()=>chatAction('prefetch')}
                    startRename={renameID === JSON.stringify([id,chat.id])} clearRename={()=>setRenameID(null)}
                    rename={async title => {
                      try { await send(state.token,'renameInline',{project:id,id:chat.id,title}) }
                      catch (reason) { setError(String(reason)); throw reason }
                    }}
                    menu={<RowMenu actions={menu} label={chat.title+' · '+t('对话操作','Chat actions')}/>}/>
                </div></RowMenu>
              })}
              {(chats.length > visible.length || (showAll.has(id) && chats.length > 8)) &&
                <button type="button" className="ml-6 rounded-md px-2 py-1 text-xs text-muted-foreground hover:bg-worktree-sidebar-accent"
                  onClick={() => setShowAll(old => {const next=new Set(old); if (next.has(id)) next.delete(id); else next.add(id); return next})}>
                  {showAll.has(id) ? t('收起','Show less') : t('显示更多','Show more')+' ('+(chats.length-visible.length)+')'}</button>}
            </div>}
          </div>
        })}
      </>}</SidebarContentViewport>
      {sidebar.canUndo && <div className={note}>{t('已删除对话','Conversation deleted')} <button onClick={() => dispatch('undo')}>{t('撤销','Undo')}</button>
        <button className="ml-1" aria-label={t('关闭','Close')} onClick={() => dispatch('dismissUndo')}><X className="size-3"/></button></div>}
      {(error || sidebar.connectionError) && <p role="status" className={note}>{error || sidebar.connectionError}</p>}
      <div className="flex items-center gap-1 px-2 py-1.5">
        <DropdownMenu><DropdownMenuTrigger className={sidebarStyles.link + ' min-w-0 flex-1 text-worktree-sidebar-foreground/70 hover:bg-worktree-sidebar-foreground/8'}
          aria-label={t('选择设备','Choose computer')}>
          <Monitor className="size-4 shrink-0 text-worktree-sidebar-foreground/30" strokeWidth={1.75}/>
          <span className="truncate">{sidebar.computers.find(x => x.id === sidebar.machine)?.title || t('设备','Computer')}</span>
        </DropdownMenuTrigger>
          <DropdownMenuContent align="start">{sidebar.computers.map(row => <DropdownMenuItem key={row.id} disabled={sidebar.switchingMachine}
            onSelect={() => dispatch('machine',{id:row.id})}>{row.title}{row.detail && ' · '+row.detail}{row.id === sidebar.machine && ' ✓'}</DropdownMenuItem>)}
            <DropdownMenuSeparator/><DropdownMenuItem onSelect={() => dispatch('pair')}>{t('连接另一台设备','Connect another computer')}</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button type="button" variant="ghost" size="icon-xs" className="text-muted-foreground"
              aria-label={t('设置','Settings')} onClick={() => dispatch('settings')}>
              <Settings className="size-3.5" />
            </Button>
          </TooltipTrigger>
          <TooltipContent side="top" sideOffset={4}>{t('设置','Settings')} ⌘,</TooltipContent>
        </Tooltip>
      </div>
    </section>
  </div>
}
