import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { ExpandableMarkdownImage } from '@upstream/components/comment-markdown/MarkdownImageLightbox'
import { NativeChatDeferredMarkdownImage } from '@upstream/components/native-chat/media/images/NativeChatDeferredMarkdownImage'
import { routeNativeChatHref } from '@upstream-shared/native-chat/file-access/native-chat-href-routing'
import { request } from './bridge'
import { AttachmentRevision, ImageContext, openPCRImage } from './images'
import { openLink } from './links'
import { useTranslate } from './translations'

export const NativeChatMarkdownImageLinkContext = createContext<string | undefined>(undefined)

export function NativeChatMarkdownImage({ src, alt }: { src?: string; alt?: string }) {
  const context = useContext(ImageContext)
  const linked = useContext(NativeChatMarkdownImageLinkContext)
  const attachmentRevision = useContext(AttachmentRevision)
  const pendingOpen = useRef<string | undefined>(undefined)
  const wrapper = useRef<HTMLSpanElement>(null)
  const [asset, setAsset] = useState<string>()
  const [failed, setFailed] = useState(false)
  const [attempt, retry] = useState(0)
  const t = useTranslate()
  const route = routeNativeChatHref(src)
  const name = alt?.trim() || (route.kind === 'file' ? route.pathText.split('/').pop() : undefined) ||
    t('auto.components.sidebar.MarkdownImageLightbox.image', 'Image')
  const reference = route.kind === 'file' ? route.pathText : src
  const version = route.kind === 'file' && route.pathText.split('/').includes('generated_images') ? attachmentRevision : 0
  const identity = context + '\u0000' + (src ?? '')
  useEffect(() => {
    let alive = true
    const id = wrapper.current?.closest<HTMLElement>('[data-pcr-message-id]')?.dataset.pcrMessageId
    setFailed(false)
    setAsset(undefined)
    if (id && reference) {
      request<string>({ kind: 'registerImage', context, id, src: reference }).then(result => {
        if (!alive) return
        setAsset(result)
        if (pendingOpen.current === identity) {
          pendingOpen.current = undefined
          openPCRImage(result)
        }
      }).catch(() => { if (alive) setFailed(true) })
    }
    return () => { alive = false }
  }, [context, identity, reference, version, attempt])
  return <span ref={wrapper} className="block max-w-full">
    {failed ? <button type="button" className="my-3 text-sm text-muted-foreground underline"
      onClick={() => retry(value => value + 1)}>{name} · {t('pcr.image.retry', 'Retry image')}</button> :
      <ExpandableMarkdownImage src={asset} alt={name} open={false}
        triggerLabel={t('components.native-chat.composer.viewAttachment', 'View image') + ' · ' + name}
        className="max-h-96 max-w-full rounded-md object-contain outline outline-1 outline-border/70"
        triggerAttributes={{ 'data-native-chat-copy-image-src': asset }}
        onError={() => setFailed(true)} onClick={event => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
            event.preventDefault(); openLink(context, event.currentTarget, src)
          }
        }} onAuxClick={event => {
          if (event.button === 1 && linked) { event.preventDefault(); event.stopPropagation(); openLink(context, event.currentTarget, linked) }
        }} onOpenChange={opened => {
          if (opened && !openPCRImage(asset)) pendingOpen.current = identity
        }} />}
  </span>
}
export const GitHubUserAttachmentImage = NativeChatDeferredMarkdownImage
export function GitHubUserAttachmentVideo({ children, href }: { children: ReactNode; href: string }) {
  return <a href={href}>{children}</a>
}
export function isGitHubUserAttachmentUrl(href?: string) {
  try {
    const url = new URL(href ?? '')
    return url.protocol === 'https:' && url.hostname === 'github.com' && url.pathname.startsWith('/user-attachments/assets/')
  } catch { return false }
}
export function isGitHubUserAttachmentVideoLink() { return false }
export function NativeChatLinkPeek({ children }: { children: ReactNode }) { return <>{children}</> }
export function useNativeChatFileLinkExists() { return undefined }
export function useNativeChatVisualMarkdownExtension() { return undefined }
