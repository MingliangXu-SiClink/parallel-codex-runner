import { createContext, useContext, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { Tooltip, TooltipContent, TooltipTrigger } from '@upstream/components/ui/tooltip'
import { Check, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, CircleCheck, List, Quote, RefreshCw, Star } from 'lucide-react'
import { AgentStateDot } from '@upstream/components/agent/status/AgentStateDot'
import type { NativeChatComposerHandle } from '@upstream/components/native-chat/composer/native-chat-composer-types'
import { post, type Snapshot } from './bridge'
import type { WorkspaceTab } from './workbench-state'
import './answer-branches.css'

type Branches = NonNullable<Snapshot['branches']>
type Context = {
  tabs: Branches; zh: boolean; context: string
  quote: () => void; canQuote: boolean
}
const BranchContext = createContext<Context | null>(null)

export function AnswerProvider({snapshot, composer, children}: {
  snapshot: Snapshot; composer: RefObject<NativeChatComposerHandle | null>; children: ReactNode
}) {
  const tabs = snapshot.branches
  const ctx = tabs ? {
    tabs, context:snapshot.context, zh:snapshot.language.startsWith('zh'),
    canQuote:Boolean(snapshot.composer && !snapshot.composer.readOnly),
    quote: () => {
      const field = composer.current
      if (!field?.acceptsText() || field.isComposing?.()) return
      const message = snapshot.messages.find(m => m.id === tabs.answerID)
      const text = message?.blocks.flatMap(b => b.type === 'text' ? [b.text] : []).join('\n')
      if (!text) return
      field.focus({caretAtEnd:true})
      const prefix = snapshot.composer?.text ? '\n\n' : ''
      field.insertPastedText(prefix+text.split('\n').map(line => '> '+line).join('\n')+'\n\n')
    }
  } : null
  return <BranchContext.Provider value={ctx}>
    {ctx && ctx.tabs.items.length > 1 && !ctx.tabs.compact && <BranchStrip key={ctx.tabs.run} ctx={ctx}/>}
    {ctx?.tabs.compact && !ctx.tabs.promptID && <CompactBranch ctx={ctx}/>}
    {children}
  </BranchContext.Provider>
}

// Mounted in the measured row, so the virtual list can account for the
// controls without interfering with history, search or copied text.
export function AnswerSlot({id}: {id:string}) {
  const ctx = useContext(BranchContext)
  if (!ctx) return null
  if (ctx.tabs.compact && id === ctx.tabs.promptID) return <CompactBranch ctx={ctx}/>
  return null
}

export function AnswerToolbar({id,children}: {id:string;children:ReactNode}) {
  const ctx = useContext(BranchContext)
  if (!ctx || id !== ctx.tabs.answerID || ctx.tabs.displayed === undefined ||
      ctx.tabs.selected !== ctx.tabs.displayed) return <>{children}</>
  return <AnswerActions key={ctx.context} ctx={ctx}>{children}</AnswerActions>
}

function Mark({item, adopted}: {item:WorkspaceTab; adopted:boolean}) {
  if (adopted) return <CircleCheck className="pcr-used" aria-hidden/>
  if (item.recommendation) return <Star className="pcr-star" aria-hidden/>
  if (item.state !== 'done') return <AgentStateDot state={item.state} size="sm" title={null}/>
  const {strokes, color} = item.mark
  return <svg className="pcr-agent-seal" viewBox="0 0 20 20" aria-hidden fill={'#'+color.toString(16).padStart(6, '0')}>
    {strokes.map(({x,y,w,h,angle},i) =>
      <rect key={i} x={x-w/2} y={y-h/2} width={w} height={h} rx={Math.min(w,h)/2}
        transform={`rotate(${angle} ${x} ${y})`}/>
    )}
  </svg>
}

function BranchPreview({item, adopted, zh}: {item:WorkspaceTab; adopted:boolean; zh:boolean}) {
  const text = item.excerpt || item.activity
  return <TooltipContent variant="tab-preview" className="pcr-agent-peek" side="bottom" sideOffset={9}
    showArrow={false} collisionPadding={8}>
    <div className="pcr-peek-heading">
      <Mark item={item} adopted={adopted}/>
      <strong>{item.label}</strong>
      <span>{adopted ? (zh ? '已采用' : 'Used') : item.recommendation || item.status}</span>
    </div>
    {text && <div className="pcr-peek-text">{text}</div>}
  </TooltipContent>
}

function CompactBranch({ctx}: {ctx:Context}) {
  const {tabs, context, zh} = ctx
  const current = tabs.items.find(x => x.agent === tabs.selected) ?? tabs.items[0]
  if (!current || tabs.items.length < 2) return null
  return <div className="pcr-compact">
    <label>
      <Mark item={current} adopted={tabs.adopted===current.agent}/>
      {current.label}<ChevronDown aria-hidden/>
      <select aria-label={zh ? '切换回答' : 'Switch answer'} disabled={!tabs.enabled}
        value={current.agent} onChange={e=>post({kind:'branch',action:'select',context,run:tabs.run,agent:Number(e.target.value)})}>
        {tabs.items.map(item=><option key={item.agent} value={item.agent}>{item.label}</option>)}
      </select>
    </label>
  </div>
}

// This row lives outside the virtual transcript. Agent changes remount the
// transcript, but don't move the pointer target, roving focus or scroll offset.
function BranchStrip({ctx}: {ctx:Context}) {
  const { tabs, context, zh } = ctx
  const { items, selected, enabled, run } = tabs
  const strip = useRef<HTMLDivElement>(null)
  const last = useRef<{agent:string; x:number} | null>(null)
  const dragSource = useRef<number | null>(null)
  const [insertion,setInsertion] = useState<{id:number; after:boolean}>()
  const [edges,setEdges] = useState({left:false,right:false})
  const current = items.find(x => x.agent === selected) ?? items[0]
  const order = items.map(item=>item.agent).join(',')
  const select = (id:number) => {
    if (enabled) post({kind:'branch',action:'select',context,run,agent:id})
  }

  useLayoutEffect(() => {
    const el = strip.current
    if (!el) return
    const wheel = (e:WheelEvent) => {
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX) || el.scrollWidth <= el.clientWidth) return
      const before = el.scrollLeft
      el.scrollLeft += e.deltaY
      if (before !== el.scrollLeft) e.preventDefault()
    }
    const updateEdges = () => {
      const left = el.scrollLeft > 1
      const right = el.scrollWidth - el.clientWidth - el.scrollLeft > 1
      setEdges(old => old.left===left && old.right===right ? old : {left,right})
    }
    const measure = () => {
      const active = el.querySelector<HTMLElement>('[aria-selected=true]')
      if (!active) return
      const box = el.getBoundingClientRect()
      const tab = active.getBoundingClientRect()
      const x = active.offsetLeft
      const agent = active.dataset.tabId!
      const old = last.current
      last.current = {agent, x}
      // Position the real selection in CSS from the very first frame. Animate
      // only the short arrival, never a sweep over the intervening labels.
      if (old && old.agent !== agent && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
        const d = Math.max(-16,Math.min(16,old.x - x))
        active.querySelector('.pcr-active-tab')?.animate([
          {transform:'translateX('+d+'px) scaleX(1.06)'},
          {transform:'none'}
        ],{duration:165,easing:'cubic-bezier(.2,.85,.28,1)'})
      }
      if (tab.left < box.left + 1) el.scrollLeft = x - 4
      else if (tab.right > box.right - 1) el.scrollLeft = x + tab.width - box.width + 4
      updateEdges()
      const {left,top,width,height} = box
      const hit = document.elementFromPoint(left + width/2, top + height/2)
      post({kind:'branchBounds',context,rect:el.contains(hit) ? [left,top,width,height] : undefined})
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    if (el.parentElement) observer.observe(el.parentElement)
    el.addEventListener('wheel',wheel,{passive:false})
    el.addEventListener('scroll',updateEdges)
    return () => {
      observer.disconnect()
      el.removeEventListener('wheel',wheel)
      el.removeEventListener('scroll',updateEdges)
      post({kind:'branchBounds',context})
    }
  },[context,selected,order,zh])

  const page = (direction:number) => {
    const el = strip.current
    if (el) el.scrollLeft += direction * Math.max(80,el.clientWidth - 96)
  }
  return <div className="pcr-switcher">
    <div className="pcr-switcher-track" data-many={items.length >= 7 || undefined}>
      {edges.left && <button className="pcr-page pcr-back" onClick={()=>page(-1)}
        aria-label={zh?'向左滚动回答':'Scroll answers left'}><ChevronLeft/></button>}
      <div className="pcr-branches" data-before={edges.left || undefined} data-after={edges.right || undefined} ref={strip} role="tablist" aria-label={zh?'切换回答':'Switch answer'}>
        {items.map((item,i)=>{
          const id = item.agent
          const active = current.agent === id
          const used = tabs.adopted === id
          const waiting = active && tabs.displayed !== undefined && tabs.displayed !== id
          const description = [used ? '' : item.recommendation, item.status].filter(Boolean).join(' · ')
          return <Tooltip key={id} delayDuration={340}>
            <TooltipTrigger asChild onFocus={e=>e.preventDefault()}>
              <button type="button" role="tab" data-tab-id={id} data-status={item.state}
                data-group={i>0 && item.synthesis!==items[i-1].synthesis || undefined}
                data-drop={insertion?.id===id ? (insertion.after?'right':'left') : undefined}
                aria-selected={active} aria-label={item.label} aria-description={description}
                aria-busy={waiting || undefined} tabIndex={active?0:-1} disabled={!enabled}
                onClick={()=>select(id)} onKeyDown={e=>{
                  if (e.metaKey || e.altKey || e.ctrlKey || e.nativeEvent.isComposing) return
                  const index = ({ArrowRight:(i+1)%items.length,ArrowLeft:(i+items.length-1)%items.length,
                    Home:0,End:items.length-1} as Record<string,number>)[e.key]
                  if (index===undefined) return
                  e.preventDefault()
                  strip.current?.querySelectorAll<HTMLButtonElement>('[role=tab]')[index]?.focus({preventScroll:true})
                  select(items[index].agent)
                }}
                draggable={enabled} onDragStart={e=>{
                  dragSource.current=id
                  e.dataTransfer.effectAllowed='move'
                  e.dataTransfer.setData('text/plain',item.label)
                }} onDragEnd={()=>{dragSource.current=null;setInsertion(undefined)}}
                onDragOver={e=>{
                  if (dragSource.current===null||dragSource.current===id) return
                  e.preventDefault()
                  const rect=e.currentTarget.getBoundingClientRect()
                  setInsertion({id, after:e.clientX>rect.left+rect.width/2})
                }} onDrop={e=>{
                  e.preventDefault()
                  if (insertion?.id===id && dragSource.current!==null) post({kind:'branch',action:'move',context,run,
                    agent:dragSource.current,target:id,after:insertion.after})
                  dragSource.current=null;setInsertion(undefined)
                }}>
                {active && <span className="pcr-active-tab" aria-hidden/>}
                <span className="pcr-mark" aria-hidden>
                  {waiting ? <RefreshCw className="pcr-pending"/> : <Mark item={item} adopted={used}/>}
                </span>
                {item.label}
              </button>
            </TooltipTrigger>
            <BranchPreview item={item} adopted={used} zh={zh}/>
          </Tooltip>
        })}
      </div>
      {edges.right && <button className="pcr-page pcr-next" onClick={()=>page(1)}
        aria-label={zh?'向右滚动回答':'Scroll answers right'}><ChevronRight/></button>}
    </div>
  </div>
}

function AnswerActions({ctx,children}: {ctx:Context;children:ReactNode}) {
  const {tabs, context, zh} = ctx
  const [open,setOpen] = useState(false)
  const agent=tabs.displayed
  if (agent===undefined || tabs.selected !== agent) return null
  const action=(action:'use'|'review'|'list')=>post({kind:'branch',action,context,run:tabs.run,agent})
  return <div className="pcr-answer-actions">
    <div className="flex flex-wrap items-center gap-1">
      {children}
      {ctx.canQuote && <button type="button" title={zh?'引用到续问':'Quote in follow-up'} aria-label={zh?'引用到续问':'Quote in follow-up'} onClick={ctx.quote}><Quote className="size-3.5"/></button>}
      {tabs.reason && <button type="button" aria-expanded={open} onClick={()=>setOpen(!open)}>
        {zh?'推荐理由':'Why recommended'}{open?<ChevronUp className="size-3.5"/>:<ChevronDown className="size-3.5"/>}
      </button>}
      {tabs.items.length>1 && !tabs.compact && <button type="button" title={zh?'回答列表':'Answer list'} aria-label={zh?'回答列表':'Answer list'} onClick={()=>action('list')}><List className="size-3.5"/></button>}
      <span className="flex-1"/>
      {tabs.adopted===agent ? <span className="flex items-center gap-1 text-emerald-600"><Check className="size-4"/>{zh?'已采用':'Used'}</span>
        : tabs.canUse ? <button type="button" data-use-answer={agent} onClick={()=>action('use')}
          title={zh?'采用这份回答并同步到原工作区':'Use this answer and sync back to the workspace'}>{zh?'采用这份':'Use this answer'}</button> : null}
    </div>
    {open && tabs.reason && <div className="mt-2 border-l-2 border-amber-500 pl-3 leading-relaxed">
      {tabs.reason}
      {tabs.partial && <span> · {zh?'评审材料有省略':'Reviewed excerpts'}</span>}
      {tabs.canReevaluate && <button type="button" onClick={()=>action('review')}
        title={zh?'重新评审会消耗模型额度':'Review again using model credits'}><RefreshCw className="size-3"/>{zh?'重新评审':'Review again'}</button>}
    </div>}
  </div>
}
