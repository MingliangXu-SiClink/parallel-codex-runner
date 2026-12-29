import { useEffect, useId, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import { ChartNoAxesColumnIncreasing, ChevronDown, ChevronRight, ChevronUp, Layers,
  LockKeyhole, Minus, Plus, SlidersHorizontal, Zap } from 'lucide-react'
import { Button } from '@upstream/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@upstream/components/ui/popover'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger, DropdownMenuRadioGroup,
  DropdownMenuRadioItem } from '@upstream/components/ui/dropdown-menu'
import { request, type ComposerState, type ExecutionChange, type ExecutionField, type ExecutionStage } from './bridge'
import { useTranslate } from './translations'
import './execution-popover.css'

type Change = (action: ExecutionChange) => void
type Panel = NonNullable<ComposerState['execution']>
type StageID = ExecutionStage['id']
type Preview = { id: StageID; value: number }

function CountControl({ stage, count, maximum, title, group, change, preview }: {
  stage: ExecutionStage; count: number; maximum: number; title: string; group?: string; change: Change
  preview?: (value?: Preview) => void
}) {
  const t = useTranslate()
  const [editing, setEditing] = useState<string>()
  const drag = useRef<AbortController | undefined>(undefined)
  useEffect(() => () => drag.current?.abort(), [])
  const minimum = stage.id === 'synthesis' ? 0 : 1
  const valid = editing === undefined || (/^[0-9]+$/.test(editing) && +editing >= minimum && +editing <= maximum)
  const step = (delta: number) => {
    setEditing(undefined)
    change({ action: 'step', stage: stage.id, value: String(delta), group })
  }
  const inputLabel = title + ' · ' + t('pcr.execution.count', 'Count')
  const hint = preview ? t('pcr.execution.scrub', 'Click to type or drag left and right to adjust') : inputLabel
  function startDrag(event: ReactMouseEvent<HTMLInputElement>) {
    const input = event.currentTarget
    if (!preview || event.button !== 0 || event.ctrlKey || input === document.activeElement) return
    // WebKit can turn a second pointerdown into pointermove while still
    // delivering mousedown. Follow mouse events beyond the number field.
    event.preventDefault()
    const origin = event.clientX
    let last: number | undefined
    const valueAt = (x: number) => {
      const delta = Math.round((x - origin) / 12)
      if (delta === 0 && last === undefined) return
      return Math.min(maximum, Math.max(minimum, count + delta))
    }
    drag.current?.abort()
    const controller = new AbortController()
    const options = { capture: true, signal: controller.signal }
    drag.current = controller
    const cancel = () => {
      controller.abort()
      drag.current = undefined
      preview?.()
    }
    window.addEventListener('blur', cancel, options)
    window.addEventListener('mousedown', cancel, options)
    window.addEventListener('mousemove', move => {
      const next = valueAt(move.clientX)
      if (next === undefined || next === last) return
      last = next
      preview?.({ id: stage.id, value: next })
    }, options)
    window.addEventListener('mouseup', release => {
      if (release.button !== 0) return
      const value = valueAt(release.clientX)
      cancel()
      if (value === undefined) {
        input.focus()
        input.select()
      } else if (value !== count) {
        // Only the released value can update a running synthesis.
        change({ action: 'count', stage: stage.id, value: String(value) })
      }
    }, options)
  }
  return <div className="pcr-counter" data-group-id={group} data-digits={(editing ?? String(count)).length}>
    <button type="button" aria-label={t('pcr.execution.less', 'Decrease') + ' ' + title}
      disabled={count <= minimum} onClick={() => step(-1)}><Minus aria-hidden /></button>
    <input type="text" role="spinbutton" inputMode="numeric" autoComplete="off" spellCheck={false}
      aria-label={inputLabel} aria-valuemin={minimum} aria-valuemax={maximum} aria-valuenow={count}
      aria-invalid={!valid} title={hint + ' (' + minimum + '–' + maximum + ')'}
      onMouseDown={startDrag}
      value={editing ?? String(count)} onFocus={event => event.currentTarget.select()}
      onChange={event => {
        const value = event.currentTarget.value.trim()
        setEditing(value)
        if (/^[0-9]+$/.test(value) && +value >= minimum && +value <= maximum)
          change({ action: 'count', stage: stage.id, value, group })
      }}
      onBlur={() => setEditing(undefined)}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing) return
        if (event.key === 'Enter') {
          event.preventDefault()
          event.stopPropagation()
          event.currentTarget.blur()
        } else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
          event.preventDefault()
          const up = event.key === 'ArrowUp'
          if (up ? count < maximum : count > minimum) step(up ? 1 : -1)
        }
      }} />
    <button type="button" aria-label={t('pcr.execution.more', 'Increase') + ' ' + title}
      disabled={count >= maximum} onClick={() => step(1)}><Plus aria-hidden /></button>
  </div>
}

function OptionMenu({ stage, field, title, change, fixed }: {
  stage: ExecutionStage; field: ExecutionField; title: string; change: Change; fixed: boolean
}) {
  const [open, setOpen] = useState(false)
  const pressed = useRef(false)
  const Icon = field.id === 'fast' ? Zap : field.id === 'effort' ? ChartNoAxesColumnIncreasing : undefined
  const label = title + ' · ' + field.label
  return <DropdownMenu open={open} onOpenChange={setOpen} modal={false}>
    <DropdownMenuTrigger className="pcr-execution-option" data-option={field.id}
      aria-label={label + ' · ' + field.title} disabled={fixed} title={label}
      // Radix handles pointerdown. WebKit and accessibility actions can send
      // a click alone. Handle only those activations to avoid toggling twice.
      onPointerDown={() => { pressed.current = true }}
      onPointerCancel={() => { pressed.current = false }}
      onClick={event => {
        if (!event.ctrlKey && (!pressed.current || event.detail === 0)) setOpen(current => !current)
        pressed.current = false
      }}>
      {Icon && <Icon aria-hidden className={field.id === 'fast' && field.value !== 'off' ? 'pcr-speed-on' : ''}/>}
      <span>{field.title}</span>
      {!fixed && <ChevronDown className="pcr-execution-arrow" aria-hidden/>}
    </DropdownMenuTrigger>
    {/* Portaled radio items belong to this editor. Keep chat's pointer router
        from moving focus back to the transcript before the click completes. */}
    <DropdownMenuContent data-native-chat-typing-redirect-ignore="true"
      aria-label={label} align="start" side="bottom" sideOffset={4}
      className="pcr-execution-menu" collisionPadding={8}>
      <DropdownMenuRadioGroup value={field.value} onValueChange={value => {
        if (value !== field.value) change({ action: field.id, stage: stage.id, value })
      }}>
        {field.choices.map(item => <DropdownMenuRadioItem key={item.value} value={item.value}
          data-value={item.value}>{item.label}</DropdownMenuRadioItem>)}
      </DropdownMenuRadioGroup>
    </DropdownMenuContent>
  </DropdownMenu>
}

function StageSymbol({ id }: { id: StageID }) {
  return <span className="pcr-stage-symbol" aria-hidden>{id === 'candidates'
    ? <svg viewBox="0 0 20 20" fill="currentColor">{[6,14].flatMap(x =>
        [6,14].map(y => <circle key={x+','+y} cx={x} cy={y} r="3.15"/>))}</svg>
    : <Layers strokeWidth={2.35}/>}</span>
}

// Keep the drawing bounded even for very large batches. The numeric editors
// always show the exact counts. An ellipsis replaces the last dot on overflow.
function AnswerFlow({ candidates, synthesis, working }: { candidates: number; synthesis: number; working: boolean }) {
  // During a run the two editors refer to different turns.
  const joined = synthesis > 0 && !working
  const uid = useId()
  const incoming = uid + '-incoming'
  const outgoing = uid + '-outgoing'
  const side = (count: number, left: boolean) => {
    const n = Math.min(count, 8)
    const pitch = Math.min(14, 60 / Math.max(n - 1, 1))
    const start = left ? 8 : 124
    const direction = left ? 1 : -1
    return Array.from({ length: n }, (_, i) => {
      const y = 36 + (i - (n - 1) / 2) * pitch
      const extra = i === n - 1 && count > n
      return <g key={i} data-flow-node={extra ? 'overflow' : left ? 'candidate' : 'synthesis'}>
        <path d={joined
          ? 'M ' + start + ' ' + y + ' C ' + (start + 29 * direction) + ' ' + y + ' ' + (66 - direction * 24) + ' 36 66 36'
          : 'M ' + start + ' ' + y + ' H ' + (synthesis ? 66 : 122)} stroke={'url(#' + (left ? incoming : outgoing) + ')'}
          fill="none" strokeWidth="1.5" strokeLinecap="round"/>
        {extra ? [-3, 0, 3].map(d => <circle key={d} cx={start + d} cy={y} r="1.05" />)
          : <circle cx={start} cy={y} r="2.75" />}
      </g>
    })
  }
  return <svg aria-hidden className="pcr-answer-flow" viewBox="0 0 132 72" fill="none">
    <defs>
      <linearGradient id={incoming} gradientUnits="userSpaceOnUse" x1="8" x2={synthesis ? 65 : 122}>
        <stop stopColor="var(--input-ink)" stopOpacity=".78"/>
        <stop offset="1" stopColor="var(--join-ink)" stopOpacity={joined ? 1 : 0}/>
      </linearGradient>
      <linearGradient id={outgoing} gradientUnits="userSpaceOnUse" x1="66" x2="124">
        <stop stopColor="var(--join-ink)" stopOpacity={joined ? 1 : 0}/>
        <stop offset="1" stopColor="var(--output-ink)" stopOpacity=".8"/>
      </linearGradient>
    </defs>
    <g fill="var(--input-ink)">{side(candidates, true)}</g>
    <g fill="var(--output-ink)">{side(synthesis, false)}</g>
    {joined && <g transform="translate(66 36)">
      <circle r="13" fill="var(--join-ink)" opacity=".12"/>
      <path fill="var(--join-ink)" d="M 0 -10 C 1.8 -3 3 -1.8 10 0 C 3 1.8 1.8 3 0 10 C -1.8 3 -3 1.8 -10 0 C -3 -1.8 -1.8 -3 0 -10Z"/>
    </g>}
  </svg>
}

function FlowHeader({ panel, change, titles }: { panel: Panel; change: Change; titles: Record<StageID, string> }) {
  const t = useTranslate()
  const [preview, setPreview] = useState<Preview>()
  const value = (stage: ExecutionStage) => preview?.id === stage.id ? preview.value : stage.count
  const [candidates, synthesis] = panel.stages
  function heading(stage: ExecutionStage) {
    const title = titles[stage.id]
    const scope = stage.locked ? t('pcr.execution.locked', 'Locked')
      : panel.working ? stage.id === 'candidates' ? t('pcr.execution.next', 'Next turn') : t('pcr.execution.current', 'This turn')
      : undefined
    return <div data-stage={stage.id} data-scrubbing={preview?.id === stage.id || undefined}
      className="pcr-stage-heading" role="group" aria-label={title}>
      <div className="pcr-stage-label"><StageSymbol id={stage.id}/><strong>{title}</strong></div>
      {stage.locked || stage.groups.length > 0 ? <span className="pcr-stage-total">× {stage.count}</span>
        : <CountControl stage={stage} title={title} count={value(stage)} maximum={panel.maximum}
            change={change} preview={setPreview}/>}
      {scope && <span className="pcr-stage-note">{stage.locked && <LockKeyhole aria-hidden/>}{scope}</span>}
    </div>
  }
  return <div className="pcr-flow-header" data-solo={value(synthesis) === 0 || undefined}>
    {heading(candidates)}
    <div className="pcr-flow-graphic">
      <AnswerFlow candidates={value(candidates)} synthesis={value(synthesis)} working={panel.working}/>
      {!value(synthesis) && <span className="pcr-off-note">{t('pcr.execution.off', 'Off')}</span>}
    </div>
    {heading(synthesis)}
  </div>
}

function StageSettings({ stage, maximum, change, title }: {
  stage: ExecutionStage; maximum: number; change: Change; title: string
}) {
  return <section data-stage={stage.id} data-locked={stage.locked || undefined} aria-label={title}>
    <span className="pcr-row-mark" title={title}><StageSymbol id={stage.id}/></span>
    {stage.groups.length > 0 ? <div className="pcr-execution-groups">
      {stage.groups.map(group => <div key={group.id} className="pcr-execution-group">
        <span>{group.title}</span>
        <CountControl stage={stage} title={group.title} count={group.count} group={group.id}
          maximum={maximum - stage.count + group.count} change={change}/>
      </div>)}
    </div> : <div className="pcr-stage-options">
      {stage.fields.map(field => {
        // Discard an open menu immediately when a running stage locks.
        const fixed = stage.locked || !field.choices.some(choice => choice.value !== field.value)
        return <OptionMenu key={field.id + String(fixed)} field={field} title={title}
          fixed={fixed} stage={stage} change={change}/>
      })}
    </div>}
  </section>
}

export function ExecutionPopover({ context, state, focusDraft }: {
  context: string; state: ComposerState; focusDraft: () => void
}) {
  const t = useTranslate()
  const panel = state.execution
  const titles = { candidates: t('pcr.execution.candidates', 'Candidate answers'), synthesis: t('pcr.execution.synthesis', 'Synthesis') }
  const label = t('pcr.execution', 'Execution configuration')
  const [error, setError] = useState(false)
  const returnToDraft = useRef(false)
  const change: Change = action => {
    setError(false)
    void request<boolean>({ kind: 'composerExecution', context, scope: state.scope,
      generation: state.executionGeneration, ...action }).then(accepted => {
      if (!accepted && 'stage' in action) setError(true)
    }, () => setError(true))
  }
  return <Popover modal={false} open={!!panel} onOpenChange={open => change({action: open ? 'open' : 'close'})}>
    <PopoverTrigger asChild>
      <Button type="button" variant="outline" size="xs" className="pcr-execution-trigger"
        aria-label={label + ' · ' + state.settingsTitle} disabled={!state.canConfigure}
        title={panel ? undefined : state.settingsDetail}>
        {state.settingsTitle}<ChevronUp aria-hidden/>
      </Button>
    </PopoverTrigger>
    {panel && <PopoverContent aria-label={label} className="pcr-execution" side="top" align="start"
      data-native-chat-typing-redirect-ignore="true"
      sideOffset={8} collisionPadding={8} wheelScroll
      onOpenAutoFocus={event => {
        event.preventDefault()
        if (event.target instanceof HTMLElement) event.target.focus({ preventScroll: true })
      }}
      onEscapeKeyDown={() => { returnToDraft.current = true }}
      onCloseAutoFocus={event => {
        if (returnToDraft.current) {
          event.preventDefault()
          returnToDraft.current = false
          focusDraft()
        }
      }}>
      <FlowHeader key={`${panel.stages[1].locked}:${panel.stages[0].groups.length}`}
        panel={panel} change={change} titles={titles}/>
      <div className="pcr-stage-list">
        {panel.stages.map(stage => <StageSettings key={stage.id} title={titles[stage.id]}
          stage={stage} maximum={panel.maximum} change={change}/>)}
      </div>
      {(panel.error || error) && <div role="status" className="pcr-execution-error">
        {panel.error || t('pcr.optionChanged', 'This setting is no longer available.')}
        {panel.error && <button type="button" onClick={() => change({action:'retry'})}>{t('pcr.execution.retry', 'Retry')}</button>}
      </div>}
      <footer>
        <button type="button" onClick={() => change({action:'more'})}>
          <SlidersHorizontal aria-hidden/>{t('pcr.execution.settings', 'More run settings')}<ChevronRight aria-hidden/>
        </button>
      </footer>
    </PopoverContent>}
  </Popover>
}
