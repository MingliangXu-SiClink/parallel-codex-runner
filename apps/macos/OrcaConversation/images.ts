import { createContext } from 'react'
import { post } from './bridge'

export const ImageContext = createContext('')
export const AttachmentRevision = createContext(0)
export function isPCRImage(source: string | undefined) {
  return Boolean(source?.startsWith('pcr-orca://conversation/image?') ||
    source?.startsWith('pcr-orca://conversation/markdown-image?'))
}

export function actOnPCRImage(source: string | undefined, kind: 'image' | 'saveImage') {
  if (!source || !isPCRImage(source)) return false
  const params = new URL(source).searchParams
  const context = params.get('context'), id = params.get('id')
  if (!context || !id) return false
  post({ kind, context, id, token: params.get('token') ?? undefined })
  return true
}
export function openPCRImage(source: string | undefined) { return actOnPCRImage(source, 'image') }
export function imageAt(target: EventTarget | null) {
  return target instanceof Element ? target.closest<HTMLElement>('[data-native-chat-copy-image-src]')?.dataset.nativeChatCopyImageSrc : undefined
}
