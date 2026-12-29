import { useLayoutEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { NativeChatQuestionCard } from '@upstream/components/native-chat/prompts/NativeChatQuestionCard'
import { NativeChatPromptStrip } from '@upstream/components/native-chat/prompts/NativeChatPromptCollapse'
import { NativeChatComposerNotices } from '@upstream/components/native-chat/composer/controls/NativeChatComposerNotices'
import { structuredQuestionCard, structuredQuestionAnswers } from '@upstream-shared/native-chat/input/questions/structured-agent-question-card'
import type { AskAnswerSelection } from '@upstream-shared/native-chat/input/questions/native-chat-ask-answer'
import { post, request, type QuestionState } from './bridge'
import { Button } from '@upstream/components/ui/button'
import { useTranslate } from './translations'
import './question.css'

export function QuestionSelector({ questions, current, onSelect }: {
  questions: QuestionState[]
  current: string
  onSelect: (id: string) => void
}) {
  const t = useTranslate()
  const selected = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    selected.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [current, questions.length])

  return (
    <div role="group" aria-label={t('pcr.questions', 'Questions')}
      className="pcr-question-selector flex shrink-0 gap-1 overflow-x-auto px-4 pt-1">
      {questions.map((item, index) => {
        const label = item.questions[0]?.header || String(index + 1)
        return (
          <button key={item.id} ref={item.id === current ? selected : undefined}
            aria-pressed={item.id === current} title={label}
            className="max-w-[65%] shrink-0 truncate rounded-md px-2 py-1 text-xs hover:bg-accent aria-pressed:bg-accent"
            onClick={() => onSelect(item.id)}>{label}</button>
        )
      })}
    </div>
  )
}

type QuestionProps = {
  context: string
  state: QuestionState
  answerInputRef: RefObject<HTMLTextAreaElement | null>
}
export function PCRQuestion(props: QuestionProps) {
  return props.state.questions.some(field => field.isSecret) ? <ProtectedQuestion {...props}/> : <QuestionCard {...props}/>
}

// The ordinary Orca question card uses a multiline editor. Secret answers stay in
// password fields and cross the bridge only when the user submits the whole request.
function ProtectedQuestion({context, state}: QuestionProps) {
  const [values, setValues] = useState(state.values)
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const inFlight = useRef(false)
  const zh = document.documentElement.lang.startsWith('zh')
  return <form className="mx-auto flex max-h-[45%] w-full max-w-3xl flex-col gap-2 overflow-auto p-4" onSubmit={async event => {
    event.preventDefault()
    if (inFlight.current) return
    inFlight.current = true; setSending(true); setError('')
    try { await request({kind:'questionAnswer', context, id:state.id, answers:values}) }
    catch (reason) { setError(String(reason)) }
    finally { inFlight.current = false; setSending(false) }
  }}>
    {state.questions.map(field => <label key={field.id} className="flex flex-col gap-1 text-sm">{field.question}
      {field.options?.length && !field.isOther ? <select required value={values[field.id] ?? ''} onChange={e => setValues({...values,[field.id]:e.target.value})}>
        <option value="" disabled>{zh?'请选择':'Select an option'}</option>{field.options.map(opt=><option key={opt.label}>{opt.label}</option>)}
      </select> : <input required type={field.isSecret ? 'password' : 'text'} autoComplete="off" maxLength={8192}
        value={values[field.id] ?? ''} className="rounded-md border border-input bg-background px-2 py-1"
        onChange={e => setValues({...values,[field.id]:e.target.value})}/>}
    </label>)}
    {error && <p role="alert">{error}</p>}
    <Button size="sm" type="submit" className="self-end" disabled={sending}>{zh?'提交回答':'Submit answer'}</Button>
  </form>
}

function QuestionCard({context, state, answerInputRef}: QuestionProps) {
  const t = useTranslate()
  const [collapsed, setCollapsed] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const answerInFlight = useRef(false)
  const questions = useMemo(() => state.questions.map(question => ({
    id: question.id,
    question: question.question,
    header: question.header,
    multiSelect: false,
    options: (question.options ?? []).map(option => ({ ...option, id: option.label })),
    freeTextQuestionId: !question.options?.length || question.isOther ? question.id : undefined,
    freeTextInput: { multiline: true }
  })), [state.questions])
  const card = useMemo(() => structuredQuestionCard(questions), [questions])
  const initial = useRef(questions.map(question => {
    const value = state.values[question.id] ?? ''
    const index = question.options.findIndex(option => option.id === value)
    return {
      selections: index >= 0 ? [index] : value ? [-1] : [],
      otherText: index >= 0 ? '' : value
    }
  }))

  const onAnswer = async (selections: AskAnswerSelection[]) => {
    const resolved = structuredQuestionAnswers(questions, selections)
    if (!resolved || answerInFlight.current) return
    answerInFlight.current = true
    setSubmitting(true)
    setFailure(null)
    const answers = Object.fromEntries(resolved.map(answer => [answer.questionId, answer.optionIds[0] ?? answer.other ?? '']))
    try {
      await request({ kind: 'questionAnswer', context, id: state.id, answers })
    } catch (error) {
      setFailure(error instanceof Error ? error.message : t('pcr.questionFailed', 'Could not send the answer.'))
    } finally {
      answerInFlight.current = false
      setSubmitting(false)
    }
  }

  return (
    <>
      {failure ? <NativeChatComposerNotices notices={[{ kind: 'error', key: state.id, text: failure }]} /> : null}
      <div hidden={collapsed} inert={collapsed} className="pcr-question contents">
        <NativeChatQuestionCard
          prompt={card.prompt} allowOther={card.allowOther} freeTextInputs={card.freeTextInputs}
          autoAdvanceChoices={false} isSubmitting={submitting} onAnswer={onAnswer}
          onCollapse={() => setCollapsed(true)} shouldFocus={state.blocking && !collapsed}
          answerInputRef={collapsed ? undefined : answerInputRef}
          draft={{
            selections: initial.current.map(value => value.selections),
            otherText: initial.current.map(value => value.otherText),
            onChange: (selections, otherText) => {
              if (answerInFlight.current) return
              const answers = Object.fromEntries(questions.map((question, index) => {
                const choice = selections[index]?.[0]
                const value = choice === -1 ? otherText[index]
                  : choice === undefined ? '' : question.options[choice]?.label
                return [question.id, value ?? '']
              }))
              post({ kind: 'questionDraft', context, id: state.id, answers })
            }
          }}
        />
      </div>
      {collapsed ? (
        <div className="shrink-0 bg-chat-pane pb-4">
          <NativeChatPromptStrip card={{ kind: 'question', prompt: card.prompt }}
            takeFocus={state.blocking} onExpand={() => setCollapsed(false)} />
        </div>
      ) : null}
    </>
  )
}
