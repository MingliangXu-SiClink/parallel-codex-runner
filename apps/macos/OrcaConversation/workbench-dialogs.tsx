import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Folder, MessageSquare } from 'lucide-react'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@upstream/components/ui/dialog'
import { DialogCancel, DialogError } from '@upstream/components/ui/dialog-parts'
import { NumberField } from '@upstream/components/settings/form-controls/SettingsFormControls'
import { Button } from '@upstream/components/ui/button'
import PaletteFilterMenu from '@upstream/components/cmd-j/PaletteFilterMenu'
import PaletteFilterChips from '@upstream/components/cmd-j/PaletteFilterChips'
import { EMPTY_PALETTE_FILTER } from '@upstream/components/cmd-j/palette-filter'
import type { PaletteFilterModel } from '@upstream/components/cmd-j/palette-filter-options'
import { buildPaletteFilterOptionSearchText } from '@upstream/components/cmd-j/palette-filter-option-list'
import { Input } from '@upstream/components/ui/input'
import { CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@upstream/components/ui/command'
import { settingsCatalog } from './settings-catalog'
import { send, type WorkbenchState, type Item } from './workbench-state'

export function ConversationDialog({ state }: { state: WorkbenchState }) {
  const l = (zh: string, en: string) => state.locale.startsWith('zh') ? zh : en
  const rename = state.route === 'rename'
  const [name, setName] = useState(state.title)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const submitting = useRef(false)
  const tooLong = Array.from(name.trim().replace(/\s+/g, ' ')).length > 200
  const blocked = pending || !!state.blockReason || (rename && (!name.trim() || tooLong))
  async function submit() {
    if (blocked || submitting.current) return
    submitting.current = true
    setPending(true)
    setError('')
    try { await send(state.token, 'confirm', { name }) }
    catch (error) { setError(error instanceof Error ? error.message : String(error)) }
    finally { submitting.current = false; setPending(false) }
  }
  return <Dialog open onOpenChange={open => { if (!open && !submitting.current) void send(state.token, 'close') }}>
    <DialogContent size={rename ? 'form' : 'confirm'} busy={pending} initialFocus={rename ? undefined : 'cancel'}>
      <DialogHeader>
        <DialogTitle>{rename ? l('重命名对话', 'Rename conversation') : l('删除对话？', 'Delete conversation?')}</DialogTitle>
        <DialogDescription>{rename ? l('对话名称', 'Conversation name') : state.title}</DialogDescription>
      </DialogHeader>
      {rename ? <Input aria-label={l('对话名称', 'Conversation name')} disabled={pending} value={name}
        onFocus={e => e.target.select()} onChange={e => setName(e.target.value)} onKeyDown={e => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); void submit() }
        }} /> : <p className="text-sm text-muted-foreground">
          {l('对话会移入这台 Mac 的「最近删除」。其他设备的对话历史、项目文件和工作副本都会保留。',
            'This conversation moves to Recently Deleted on this Mac. History on other devices, project files and working copies are kept.')}
        </p>}
      {(error || state.blockReason || tooLong) && <DialogError>
        {error || state.blockReason || l('名称最多 200 个字符', 'Names can contain up to 200 characters')}
      </DialogError>}
      <DialogFooter><DialogCancel />
        <Button variant={rename ? 'default' : 'destructive'} size="sm" disabled={blocked} onClick={() => void submit()}>
          {rename ? l('保存', 'Save') : l('删除', 'Delete')}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}

export function JumpPalette({ state }: { state: WorkbenchState }) {
  const { l, sections } = settingsCatalog(state.locale, [])
  const [filter, setFilter] = useState(EMPTY_PALETTE_FILTER)
  const input = useRef<HTMLInputElement | null>(null)
  const [dialog, setDialog] = useState<HTMLElement | null>(null)
  const attachInput = useCallback((node: HTMLInputElement | null) => {
    input.current = node
    setDialog(node?.closest<HTMLElement>('[role=dialog]') ?? null)
  }, [])
  const model = useMemo<PaletteFilterModel>(() => {
    const counts = new Map<string, number>()
    for (const conversation of state.conversations) if (conversation.projectId) {
      counts.set(conversation.projectId, (counts.get(conversation.projectId) ?? 0) + 1)
    }
    return {
      hosts: [], repositories: state.projects.map(p => ({ id: p.id, label: p.title, detail: p.detail,
        count: 1 + (counts.get(p.id) ?? 0), searchText: buildPaletteFilterOptionSearchText(p.title, p.detail) })),
      repoIdsByProjectKey: new Map(state.projects.map(p => [p.id, [p.id]])), hostIdsByRepoId: new Map(),
      repoById: new Map(), equivalentHostIdsById: new Map(), defaultHostId: 'local'
    }
  }, [state.projects, state.conversations])
  const scoped = filter.repoIds.length > 0
  const projects = scoped ? state.projects.filter(p => filter.repoIds.includes(p.id)) : state.projects
  const conversations = scoped ? state.conversations.filter(c => c.projectId && filter.repoIds.includes(c.projectId)) : state.conversations
  const close = () => { void send(state.token, 'close') }
  function items(list: Item[], kind: 'project' | 'conversation', Icon: typeof Folder) {
    return list.map(item => <CommandItem key={item.id} value={kind + '/' + item.id}
      keywords={[item.title, item.detail]} onSelect={() => void send(state.token, 'jump', { kind, id: item.id })}>
      <Icon className="size-4" /><span className="min-w-0 flex-1 truncate">{item.title}</span>
      <span className="max-w-[45%] truncate text-xs text-muted-foreground">{item.detail}</span>
    </CommandItem>)
  }
  const key = (label: string) => <kbd className="rounded-full border border-border/60 bg-muted/35 px-2 py-0.5 text-[10px] font-medium">{label}</kbd>
  return <CommandDialog open title={l('快速跳转', 'Jump to…')} description={l('搜索工作区、当前工作区的对话和设置。', 'Search workspaces, chats in this workspace and settings.')}
    onOpenChange={open => { if (!open) close() }} surface="palette"
    contentClassName="top-[min(10%,4rem)] w-[900px] max-w-[96vw] max-h-[min(90vh,calc(100vh-1.5rem))] overflow-hidden"
    commandProps={{ loop: true, className: 'jump-palette-command bg-transparent' }}>
    <CommandInput ref={attachInput} truncatePlaceholder
      wrapperClassName="mx-3 mt-3 rounded-lg border border-border/55 bg-muted/28 px-3.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]"
      iconClassName="mr-2.5 h-4 w-4 text-muted-foreground/60" className="h-12 min-w-0 flex-1"
      trailing={<PaletteFilterMenu model={model} filter={filter} onFilterChange={setFilter}
        onRequestInputFocus={() => input.current?.focus()} portalContainer={dialog} />}
      placeholder={l('搜索工作区、对话、设置…', 'Search workspaces, chats and settings…')} />
    <PaletteFilterChips model={model} filter={filter} onFilterChange={setFilter} />
    <CommandList className="max-h-[min(58vh,480px)] scrollbar-sleek">
      <CommandEmpty>{l('没有匹配的结果', 'No matching results')}</CommandEmpty>
      {projects.length > 0 && <CommandGroup heading={l('工作区', 'Workspaces')}>{items(projects, 'project', Folder)}</CommandGroup>}
      {conversations.length > 0 && <CommandGroup heading={l('当前工作区的对话', 'Chats in this workspace')}>{items(conversations, 'conversation', MessageSquare)}</CommandGroup>}
      {!scoped && <CommandGroup heading={l('设置', 'Settings')}>{sections.map(s => <CommandItem key={s.id} value={'setting/' + s.id}
        keywords={[s.title, s.description]} onSelect={() => void send(state.token, 'jump', { kind:'setting', id:s.id })}>
        <s.icon className="size-4" />{s.title}</CommandItem>)}</CommandGroup>}
    </CommandList>
    <div className="flex items-center gap-2 border-t border-border/60 px-4 py-2 text-xs text-muted-foreground">
      {key('↑ ↓')}{l('选择', 'Navigate')}{key('↵')}{l('打开', 'Open')}{key('Esc')}{l('关闭', 'Close')}
    </div>
  </CommandDialog>
}

export function AddAgentsDialog({ state }: { state: WorkbenchState }) {
  const l = (zh: string, en: string) => state.locale.startsWith('zh') ? zh : en
  const [count, setCount] = useState(Math.max(1, Math.min(state.count, state.maximum)))
  return <Dialog open onOpenChange={open => { if (!open) void send(state.token, 'close') }}>
    <DialogContent size="form">
      <DialogHeader><DialogTitle>{l('追加候选 Agent', 'Add candidates')}</DialogTitle>
        <DialogDescription>{l('为当前问题运行更多候选 Agent。', 'Run more candidate Agents for the current question.')}</DialogDescription>
      </DialogHeader>
      <NumberField label={l('追加数量', 'Additional Agents')} value={count} min={1} max={state.maximum}
        integer onChange={setCount} />
      {state.blockReason && <DialogError>{state.blockReason}</DialogError>}
      <DialogFooter><DialogCancel /><Button size="sm" disabled={!!state.blockReason || count > state.maximum}
        onClick={() => void send(state.token, 'add', { count })}>{l('追加', 'Add')}</Button></DialogFooter>
    </DialogContent>
  </Dialog>
}

export function NativeDialog({ state }: { state: WorkbenchState }) {
  const l = (zh: string, en: string) => state.locale.startsWith('zh') ? zh : en
  const run = state.route === 'run'
  const label = run ? l('运行设置', 'Run settings') : l('续问队列', 'Follow-up queue')
  return <Dialog open onOpenChange={open => { if (!open) void send(state.token, 'close') }}>
    <DialogContent size="list" showCloseButton className={'flex max-w-[calc(100vw-3rem)] flex-col gap-0 overflow-hidden p-0 ' +
      (run ? 'h-[min(740px,calc(100vh-3rem))] sm:max-w-[740px]' : 'h-[min(520px,calc(100vh-3rem))] sm:max-w-[600px]')}>
      <DialogHeader className="shrink-0 border-b border-border px-5 py-4 pr-12">
        <DialogTitle>{label}</DialogTitle><DialogDescription>{state.title}</DialogDescription>
      </DialogHeader>
      <NativeDialogBody state={state} label={label} />
    </DialogContent>
  </Dialog>
}

function NativeDialogBody({ state, label }: { state: WorkbenchState; label: string }) {
  const body = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const element = body.current
    if (!element) return
    function report() {
      if (!element) return
      const {x, y, width, height} = element.getBoundingClientRect()
      void send(state.token, 'slot', { page: state.route, x, y, width, height })
    }
    const dialog = element.closest('[role=dialog]')
    const observer = new ResizeObserver(report)
    observer.observe(element)
    dialog?.addEventListener('animationend', report)
    // The dialog stays centered while the window is resized above its maximum content width.
    window.addEventListener('resize', report)
    report()
    return () => { observer.disconnect(); dialog?.removeEventListener('animationend', report); window.removeEventListener('resize', report) }
  }, [state.token, state.route])
  return <div ref={body} className="min-h-0 flex-1" role="region" aria-label={label} tabIndex={0}
        onFocus={() => void send(state.token, 'focusNative')} />
}
