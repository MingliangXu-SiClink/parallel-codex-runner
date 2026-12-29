import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { SettingsSidebar } from '@upstream/components/settings/navigation/SettingsSidebar'
import { SettingsHeader } from '@upstream/components/settings/navigation/SettingsHeader'
import { buildSettingsSearchResults } from '@upstream/components/settings/navigation/settings-search-results'
import { applySettingsTargetHighlightBleed, clearSettingsTargetHighlightBleed, SETTINGS_TARGET_HIGHLIGHT_CLASS_NAME } from '@upstream/components/settings/section-layout/settings-target-highlight'
import { SettingsGroup } from '@upstream/components/settings/section-layout/SettingsGroup'
import { NumberField, SettingsRow, SettingsSegmentedControl, SettingsSwitchRow } from '@upstream/components/settings/form-controls/SettingsFormControls'
import { getChatWidthOptions } from '@upstream/components/settings/appearance/chat/chat-appearance-search'
import { resolveNativeChatAppearanceSettings } from '@upstream-shared/native-chat/settings/native-chat-appearance-settings'
import { Button } from '@upstream/components/ui/button'
import { Select, SelectTrigger, SelectValue, SelectItem, SelectContent } from '@upstream/components/ui/select'
import { useTranslate } from './translations'
import { useAppStore } from './session-store'
import { settingsCatalog, type Catalog } from './settings-catalog'
import { send, type WorkbenchState, type Choice } from './workbench-state'

function ChoiceField({ label, options, value, change }: { label: string; options: Choice[]; value: string; change: (value: string) => void }) {
  return <Select value={value} onValueChange={change}>
    <SelectTrigger aria-label={label} size="sm"><SelectValue /></SelectTrigger>
    <SelectContent position="popper" className="max-h-72">{options.map(o =>
      <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}</SelectContent>
  </Select>
}

function PreferenceRows({ state, catalog }: { state: WorkbenchState; catalog: Catalog }) {
  const { rows, l } = catalog
  const t = useTranslate()
  const change = (key: string, value: string | boolean | number) => void send(state.token, 'preference', { key, value })
  const switchRow = (key: 'completion' | 'expandWork', description?: string) =>
    <div id={key} data-settings-row=""><SettingsSwitchRow label={rows[key].title} description={description}
      checked={state[key]} onChange={value => change(key, value)} /></div>
  const choice = (key: 'language' | 'theme' | 'accent' | 'textSize') => {
    const { value, options } = state.choices[key]
    const label = rows[key].title
    return <SettingsRow key={key} id={key} label={label} control={key === 'accent'
      ? <ChoiceField label={label} value={value} options={options} change={v => change(key, v)} />
      : <SettingsSegmentedControl ariaLabel={label} value={value} options={options} onChange={v => change(key, v)} />} />
  }
  if (state.page === 'general') return <>
    <SettingsGroup title={l('语言', 'Language')}>{choice('language')}</SettingsGroup>
    <SettingsGroup title={l('显示与界面', 'Appearance')}>{choice('theme')}{choice('accent')}{choice('textSize')}</SettingsGroup>
  </>
  if (state.page === 'notifications') return <SettingsGroup title={l('任务通知', 'Task notifications')}>
    {switchRow('completion', l('所有 Agent 都结束后，在应用位于后台时通知。', 'Notify when all Agents finish while the app is in the background.'))}
    <SettingsRow id="systemNotifications" label={rows.systemNotifications.title} control={<Button variant="outline" size="sm"
      onClick={() => void send(state.token, 'systemNotifications')}>{l('打开系统设置', 'Open System Settings')}</Button>} />
  </SettingsGroup>
  const appearance = resolveNativeChatAppearanceSettings({
    fontSize: Math.round(16 * state.textScale), codeFontSize: Math.round(12 * state.textScale), ...state.chat
  })
  const number = (key: 'fontSize' | 'codeFontSize' | 'contrast', min: number, max: number, defaultValue: number) =>
    <div id={key} data-settings-row=""><NumberField label={rows[key].title} value={appearance[key]} min={min} max={max}
      defaultValue={defaultValue} integer suffix={key === 'contrast' ? '%' : 'px'} onChange={v => change(key, v)} /></div>
  return <>
    <SettingsGroup title={l('对话', 'Chat')}>
      <SettingsRow id="fontFamily" label={rows.fontFamily.title} control={<ChoiceField label={rows.fontFamily.title}
        value={appearance.fontFamily || 'system'} options={[{ value: 'system', label: l('系统字体', 'System font') },
          ...state.fonts.map(name => ({ value: name, label: name }))]} change={v => change('fontFamily', v)} />} />
      {number('fontSize', 12, 20, Math.round(16 * state.textScale))}
      {number('codeFontSize', 10, 18, Math.round(12 * state.textScale))}
      <SettingsRow id="width" label={rows.width.title} control={<SettingsSegmentedControl
        ariaLabel={rows.width.title} value={appearance.width} options={getChatWidthOptions(t)} onChange={v => change('width', v)} />} />
      {number('contrast', 50, 150, 100)}
      <SettingsRow id="reset" label={rows.reset.title} control={<Button variant="outline" size="sm"
        onClick={() => change('reset', true)}>{l('重置', 'Reset')}</Button>} />
    </SettingsGroup>
    <SettingsGroup title={l('链接', 'Links')}>
      <SettingsRow id="linkClick" label={rows.linkClick.title} control={<SettingsSegmentedControl
        ariaLabel={rows.linkClick.title} value={state.chat.linkClick ?? 'actions'} onChange={v => change('linkClick', v)}
        options={[{ value: 'actions', label: l('显示操作', 'Show actions') }, { value: 'open', label: l('直接打开', 'Open') },
          { value: 'none', label: l('只用 ⌘ 单击打开', 'Require ⌘-click') }]} />} />
    </SettingsGroup>
    <SettingsGroup title={l('工作过程', 'Work details')}>{switchRow('expandWork')}</SettingsGroup>
  </>
}

export function SettingsPage({ state }: { state: WorkbenchState }) {
  const catalog = useMemo(() => settingsCatalog(state.locale, state.projects), [state.locale, state.projects])
  const candidates = useMemo(() => buildSettingsSearchResults([...catalog.sections, ...catalog.repoSections], () => undefined), [catalog])
  const pane = catalog.sections.find(s => s.id === state.page)
  const search = useRef<HTMLInputElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const [target, setTarget] = useState<{page: string; id: string} | null>(state.settingsRow ? { page: state.page, id: state.settingsRow } : null)
  function select(page: string, id = page) {
    useAppStore.getState().setSettingsSearchQuery('')
    setTarget({page, id})
    void send(state.token, 'section', { id: page })
  }
  const close = () => { void send(state.token, 'close') }
  const native = !['general', 'appearance', 'notifications'].includes(state.page)
  useLayoutEffect(() => {
    const element = body.current
    if (!native || !element) return
    const report = () => {
      const { x, y, width, height } = element.getBoundingClientRect()
      // Positioned native controls share the shell's layout origin, independent of its entry animation.
      const shell = element.closest('.settings-view-shell')!.getBoundingClientRect()
      void send(state.token, 'slot', { page: state.page, x: x - shell.x, y: y - shell.y, width, height })
    }
    report()
    const observer = new ResizeObserver(report)
    observer.observe(element)
    return () => observer.disconnect()
  }, [native, state.page, state.token])
  useLayoutEffect(() => {
    if (!target || target.page !== state.page) return
    const row = document.getElementById(target.id)
    if (!row) { body.current?.scrollTo(0, 0); return }
    row.scrollIntoView({block:'nearest'})
    row.classList.remove(SETTINGS_TARGET_HIGHLIGHT_CLASS_NAME)
    applySettingsTargetHighlightBleed(row)
    void row.offsetWidth
    row.classList.add(SETTINGS_TARGET_HIGHLIGHT_CLASS_NAME)
    const clear = () => { row.classList.remove(SETTINGS_TARGET_HIGHLIGHT_CLASS_NAME); clearSettingsTargetHighlightBleed(row) }
    const timer = setTimeout(clear, 1500)
    return () => { clearTimeout(timer); clear() }
  }, [target, state.page])
  useEffect(() => {
    function handle(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || document.querySelector('[data-state=open][role=listbox]')) return
      if (event.key === 'Escape') { event.preventDefault(); close() }
      if (event.metaKey && event.key.toLowerCase() === 'f') { event.preventDefault(); search.current?.focus(); search.current?.select() }
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [state.token])
  return <div className="settings-view-shell flex h-full min-h-0 flex-1 overflow-hidden bg-background text-foreground">
    <SettingsSidebar activeSectionId={state.page} settings={null} generalGroups={catalog.groups}
      repoSections={catalog.repoSections} searchCandidates={candidates} searchInputRef={search} searchAutoFocus
      onBack={close} onSelectSection={id => select(id)} onOpenSearchResult={r => select(r.section.id, r.targetId)} />
    <main className="flex min-w-0 flex-1 flex-col">
      <SettingsHeader title={pane?.title ?? ''} onGeneral={() => select('general')} onClose={close} />
      <div key={state.page} ref={body} tabIndex={native ? 0 : undefined} aria-label={native ? pane?.title : undefined}
        onFocus={native ? () => { void send(state.token, 'focusNative') } : undefined} className="min-h-0 flex-1 overflow-y-auto scrollbar-sleek [scrollbar-gutter:stable]">
        {!native && <div className="mx-auto flex w-full max-w-[784px] flex-col gap-6 px-8 pt-6 pb-24">
          <PreferenceRows state={state} catalog={catalog} /></div>}
      </div>
    </main>
  </div>
}
