import { createRoot } from 'react-dom/client'
import { Download } from 'lucide-react'
import { Toaster } from 'sonner'
import { Button } from '@upstream/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@upstream/components/ui/tooltip'
import { PanZoomImageDialog } from '@upstream/components/editor/document-images/PanZoomImageDialog'
import { getPinchZoomFactor } from '@upstream/components/editor/viewer-viewport/image-viewer-zoom'
import { requestFrontDialogViewerZoom } from '@upstream/components/editor/viewer-viewport/viewer-zoom-request'
import { LocaleContext, setLocale } from './translations'
import { setAppearance } from './session-store'

type Media = {
  src: string; title: string; language: string; dark: boolean; index: number; count: number
}
type Action = 'ready' | 'error' | 'close' | 'previous' | 'next' | 'save' | 'copyPNG' | 'menu'
type WebKitMediaHost = { postMessage(message: { kind: Action; src: string; data: string }): Promise<unknown> }
const host = (window as Window & { webkit: { messageHandlers: { pcrMedia: WebKitMediaHost } } }).webkit.messageHandlers.pcrMedia
let current: Media | undefined
function action(kind: Action, data?: string) {
  return host.postMessage({ kind, src: current?.src ?? '', data: data ?? '' })
}
window.api = { ui: {
  writeClipboardImage: async data => { await action('copyPNG', data) },
  writeClipboardText: async () => {}, markPlainTextContextMenuTarget() {}
} }
// WebKit reports trackpad pinches as gesture events. Orca's Chromium host sends Ctrl+wheel.
type WebKitPinch = MouseEvent & { scale: number }
let pinchCanvas: Element | null = null
let previousScale = 1
document.addEventListener('gesturestart', event => {
  pinchCanvas = event.target instanceof Element ? event.target.closest('[data-testid="pan-zoom-image-canvas"]') : null
  if (pinchCanvas) { event.preventDefault(); previousScale = 1 }
}, { passive: false })
document.addEventListener('gesturechange', event => {
  if (!pinchCanvas) return
  const { scale, clientX, clientY } = event as WebKitPinch
  if (!Number.isFinite(scale) || scale <= 0) return
  event.preventDefault()
  const deltaY = Math.log(scale / previousScale) / Math.log(getPinchZoomFactor(1, 0))
  previousScale = scale
  pinchCanvas.dispatchEvent(new WheelEvent('wheel', { ctrlKey: true, deltaY, clientX, clientY, cancelable: true }))
}, { passive: false })
document.addEventListener('gestureend', () => { pinchCanvas = null })
const root = createRoot(document.getElementById('root')!, { onUncaughtError: () => { void action('error') } })
Object.assign(window, {
  pcrImageZoom: requestFrontDialogViewerZoom,
  pcrShowImage(media: Media) {
    pinchCanvas = null
    current = media
    setLocale(media.language)
    setAppearance(media.dark, 1)
    const save = media.language.startsWith('zh') ? '另存为图片…' : 'Save Image As…'
    const gallery = media.count > 1
    root.render(<LocaleContext.Provider value={media.language}>
      <PanZoomImageDialog open title={media.title} showTitle src={media.src}
        onOpenChange={open => { if (!open) void action('close') }}
        fallback={<span role="status" className="text-sm text-muted-foreground">{media.language.startsWith('zh') ? '无法预览此图片' : 'Preview unavailable'}</span>}
        onContextMenu={event => { event.preventDefault(); void action('menu') }}
        onPrevious={gallery ? (media.index > 0 ? () => { void action('previous') } : null) : undefined}
        onNext={gallery ? (media.index + 1 < media.count ? () => { void action('next') } : null) : undefined}
        toolbarActions={<Tooltip><TooltipTrigger asChild>
          <Button type="button" variant="ghost" size="icon-sm" aria-label={save}
            onClick={() => { void action('save') }}><Download /></Button>
        </TooltipTrigger><TooltipContent side="bottom" sideOffset={4}>{save}</TooltipContent></Tooltip>} />
      <Toaster theme={media.dark ? 'dark' : 'light'} />
    </LocaleContext.Provider>)
  }
})
void action('ready')
