import { routeNativeChatHref } from '@upstream-shared/native-chat/file-access/native-chat-href-routing'
import { parseFileLinkLocation } from '@upstream-shared/file-links/file-link-location'
import { post } from './bridge'

export function openLink(context: string, anchor: Element, href: string | undefined) {
  const id = anchor.closest<HTMLElement>('[data-pcr-message-id]')?.dataset.pcrMessageId
  const destination = routeNativeChatHref(href)
  if (destination.kind === 'web') {
    post({ kind: 'link', context, id, href: destination.url })
  } else if (destination.kind === 'file') {
    const location = destination.pathKind === 'literal' || destination.line !== null
      ? destination : parseFileLinkLocation(destination.pathText) ?? destination
    post({ kind: 'link', context, id, filePath: location.pathText, line: location.line })
  }
}

import type { MouseEvent } from 'react'
import type { LinkActionRequest } from '@upstream/components/link-actions/link-action-request'
import { translate } from './translations'

export function linkActions(event: MouseEvent<HTMLElement>, href: string | undefined, context: string,
  show: (request: LinkActionRequest) => void, behavior: 'actions' | 'open' | 'none' = 'actions') {
  event.preventDefault()
  const route = routeNativeChatHref(href)
  if (route.kind !== 'web' && route.kind !== 'file') return
  const anchor = event.currentTarget
  const run = () => openLink(context, anchor, href)
  if (event.metaKey || event.ctrlKey || behavior === 'open') { run(); return }
  if (behavior === 'none') return
  const bounds = anchor.getBoundingClientRect()
  const web = route.kind === 'web'
  const destination = web ? route.url : route.pathText
  show({ anchorX: event.detail ? event.clientX : bounds.left, anchorY: event.detail ? event.clientY : bounds.bottom,
    kind: web ? 'url' : 'file', destination,
    primary: { external: web, label: web ? translate('pcr.link.openURL', 'Open in browser') : translate('pcr.link.openFile', 'Open file'), run },
    restoreFocus: () => { if (anchor.isConnected) anchor.focus({ preventScroll: true }) }
  })
}
