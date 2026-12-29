import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '@upstream/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '@upstream/components/ui/tooltip'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@upstream/components/ui/dialog'
import { ProviderSegment } from '@upstream/components/status-bar/usage/StatusBarProviderSegment'
import { UsageUnitLabel, usageChipShowsPercentage } from '@upstream/components/status-bar/usage/usage-unit-label'
import { UsageRosterPanel } from '@upstream/components/status-bar/usage/UsageRosterPanel'
import { ProviderDetailsMenu, useStatusBarMenuFocusHandoff } from '@upstream/components/status-bar/usage/ProviderDetailsMenu'
import { AccountSwitchSection } from '@upstream/components/status-bar/accounts/AccountSwitchList'
import { AccountSwitchRowItem } from '@upstream/components/status-bar/accounts/AccountSwitchRowItem'
import { AccountUsageGauge } from '@upstream/components/status-bar/accounts/AccountUsageGauge'
import { formatWindowLabel } from '@upstream/components/status-bar/usage/rate-limit-window-localized-label'
import { getDisplayedUsagePercentage } from '@upstream-shared/agent-usage/display/usage-percentage-display'
import type { ProviderRateLimits, RateLimitWindow } from '@upstream-shared/agent-usage/rate-limits/rate-limit-types'
import { useTranslate, useIntlLocale } from './translations'
import { send, type CodexUsage, type UsageLimit, type UsageWindow, type WorkbenchState } from './workbench-state'

function rateWindow(w: UsageWindow): RateLimitWindow | null {
  if (!Number.isFinite(w.usedPercent) || !w.windowMinutes || w.windowMinutes < 1) return null
  return { usedPercent: w.usedPercent!, windowMinutes: w.windowMinutes,
    resetsAt: w.resetsAt ? w.resetsAt * 1000 : null, resetDescription: null }
}

function usageWindows(usage: CodexUsage) {
  const main = usage.limits.find(limit => limit.id === 'codex')
  const windows = (main?.windows ?? []).filter(w => rateWindow(w) !== null)
  const weekly = windows.find(w => w.windowMinutes === 10080)
  const session = windows.find(w => w.windowMinutes === 300) ?? windows.find(w => w !== weekly)
  const extra = usage.limits.flatMap(limit => {
    const other = limit.windows.filter(w => w !== weekly && w !== session)
    return other.length ? [{ ...limit, windows: other }] : []
  })
  const status = usage.status === 'loading' ? 'fetching' : usage.status === 'available' ? 'ok' : 'error'
  const provider: ProviderRateLimits = { provider: 'codex', session: session ? rateWindow(session) : null,
    weekly: weekly ? rateWindow(weekly) : null, status, planType: usage.plan ?? null, updatedAt: usage.fetchedAt * 1000,
    error: usage.notice ?? null, usageMetadata: usage.status === 'not_logged_in' ? { failureKind: 'missing-credentials' } : undefined }
  return { provider, extra }
}

function WindowReadings({ limits, display }: { limits: UsageLimit[]; display: CodexUsage['display'] }) {
  return <div className="space-y-1 text-xs">{limits.flatMap(limit => limit.windows.map(w => (
    <div key={limit.id + ':' + w.id} className="flex items-baseline justify-between gap-3">
      <span className="min-w-0 truncate text-muted-foreground">{limit.name} {w.windowMinutes ? formatWindowLabel(w.windowMinutes) : ''}</span>
      <span className="tabular-nums">{Number.isFinite(w.usedPercent) ? getDisplayedUsagePercentage(w.usedPercent!, display) + '%' : '—'}</span>
    </div>
  )))}</div>
}

export default function UsageFooter({ state, usage }: { state: WorkbenchState; usage: CodexUsage }) {
  const t = useTranslate()
  const locale = useIntlLocale()
  const [page, setPage] = useState<'closed' | 'menu' | 'history'>('closed')
  const row = useRef<HTMLDivElement>(null)
  const [menuFits, setMenuFits] = useState(false)
  useLayoutEffect(() => {
    // The native host expands from a 24px footer. Position the portal in the resized viewport.
    const resized = () => setMenuFits(window.innerHeight > (row.current?.offsetHeight ?? 24) + 32)
    resized()
    window.addEventListener('resize', resized)
    return () => window.removeEventListener('resize', resized)
  }, [])
  const action = (name: string, values?: Record<string, unknown>) => { void send(state.token, name, values) }
  const { provider, extra } = useMemo(() => usageWindows(usage), [usage])
  const focus = useStatusBarMenuFocusHandoff()
  const active = usage.accounts?.find(account => account.active)
  useLayoutEffect(() => {
    const el = row.current
    if (!el) return
    const measure = () => action('width', { value: Math.ceil(el.getBoundingClientRect().width) })
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [state.token])
  useLayoutEffect(() => { action('expanded', { value: page !== 'closed' }) }, [page, state.token])
  const manage = () => { setPage('closed'); action('accounts') }
  const details = t('auto.components.status.bar.UsageRosterPanel.usageDetails', 'Usage details & history')
  const percentage = usage.display === 'used' ? t('auto.components.status.bar.usageUnitLabel.used', 'Used')
    : t('auto.components.status.bar.usageUnitLabel.remaining', 'Remaining')
  const refresh = t('auto.components.status.bar.StatusBar.3325d996cb', 'Refresh rate limits')
  return <>
    <div ref={row} data-usage-row="" className="absolute bottom-0 left-0 flex h-6 w-max items-center gap-3 pl-3 pr-1 text-[11px] text-muted-foreground">
      <DropdownMenu modal={false} open={page === 'menu' && menuFits}
        onOpenChange={open => { if (open) focus.reset(); setPage(current => open ? 'menu' : current === 'menu' ? 'closed' : current) }}>
        <DropdownMenuTrigger asChild>
          <button type="button" data-usage-trigger="" aria-label={t('auto.components.status.bar.UsageRosterPanel.title', 'Usage')}
            className="inline-flex items-center gap-3 rounded px-1 py-0.5 hover:bg-accent/70">
            {usageChipShowsPercentage(provider, usage.mode, t) && <UsageUnitLabel display={usage.display} />}
            <ProviderSegment p={provider} display={usage.display} mode={usage.mode} />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="top" align="start" sideOffset={8} collisionPadding={{ top: 8, bottom: 32, left: 8, right: 8 }}
          onPointerDownOutside={focus.onPointerDownOutside} onCloseAutoFocus={focus.onCloseAutoFocus} variant="picker" className="w-[440px] max-w-[calc(100vw-1rem)]">
          <UsageRosterPanel providers={[provider]} display={usage.display} statusBarUsageMode={usage.mode}
            onStatusBarUsageModeChange={value => action('mode', { value })} isRefreshing={usage.refreshing}
            onRefresh={() => action('refresh')} onOpenProvider={manage} onSignIn={manage} canSignIn={() => true}
            onManageAccounts={manage} onUsageDetails={() => setPage('history')}
            renderRow={(p, content) =>
              <ProviderDetailsMenu provider={p} asSubmenu triggerContent={content} variant="account" accountLabel={active?.label}
                ariaLabel={t('auto.components.status.bar.StatusBar.ba55303942', 'Open Codex details and account switcher')}
                panelFooter={<>
                  {extra.length > 0 && <WindowReadings limits={extra} display={usage.display} />}
                  {usage.notice && <div role="status" className="text-xs text-muted-foreground">{usage.notice}</div>}
                  {usage.bindings && <div className="whitespace-pre-line text-xs text-muted-foreground">{usage.bindings}</div>}
                </>}>
                {usage.accountError && <div role="status" className="px-3 py-2 text-xs text-muted-foreground">{usage.accountError}</div>}
                {usage.accounts && <AccountSwitchSection heading={t('auto.components.status.bar.AccountSwitchList.accounts', 'Accounts')}
                  targets={usage.accounts} panelShowsActiveAccount onOpenSettings={manage}>
                  {usage.accounts.map(a => <AccountSwitchRowItem key={a.id} label={a.label} detail={a.detail} active={a.active}
                    disabled={a.active || usage.switching}
                    onSelect={event => { event.preventDefault(); action('switch', { id: a.id }) }}>
                    {a.active && <AccountUsageGauge limits={p} isFetching={usage.refreshing} />}
                  </AccountSwitchRowItem>)}
                </AccountSwitchSection>}
              </ProviderDetailsMenu>} />
        </DropdownMenuContent>
      </DropdownMenu>
      <Tooltip><TooltipTrigger asChild>
      <button type="button" data-usage-refresh="" onClick={() => action('refresh')} disabled={usage.refreshing}
        className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
        aria-label={refresh} title={t('auto.components.status.bar.StatusBar.c8857b40f7', 'Refresh usage data')}>
        <RefreshCw size={11} className={usage.refreshing ? 'animate-spin' : ''} />
      </button>
      </TooltipTrigger><TooltipContent side="top">{t('auto.components.status.bar.StatusBar.c8857b40f7', 'Refresh usage data')}</TooltipContent></Tooltip>
    </div>
    {page === 'history' && <Dialog open onOpenChange={open => { if (!open) setPage('closed') }}>
      <DialogContent className="max-w-lg" aria-describedby={undefined}>
        <DialogHeader><DialogTitle>{details}</DialogTitle></DialogHeader>
        <div className="flex items-baseline justify-between text-xs text-muted-foreground">
          <span>{t('pcr.usage.observations', 'Readings on this computer')}</span><span>{percentage}</span>
        </div>
        <div className="max-h-[55vh] overflow-y-auto">
          {usage.history.length ? usage.history.map(sample => <section key={sample.fetchedAt} className="space-y-2 border-t border-border py-3">
            <time className="text-xs font-medium">{new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(sample.fetchedAt * 1000)}</time>
            <WindowReadings limits={sample.limits} display={usage.display} />
          </section>) : <p className="text-sm text-muted-foreground">{usage.notice ?? t('pcr.usage.noReadings', 'No readings yet')}</p>}
        </div>
      </DialogContent>
    </Dialog>}
  </>
}
