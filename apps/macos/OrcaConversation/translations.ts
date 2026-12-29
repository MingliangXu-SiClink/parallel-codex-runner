import { createContext, useContext } from 'react'
import { createOrcaI18n } from '@upstream-shared/i18n/orca-i18n-instance'
import type { TOptions } from 'i18next'
import { initReactI18next } from 'react-i18next'
import resources from './strings.generated.json'

const catalog = createOrcaI18n({
  loadCatalog: () => undefined,
  englishResources: resources.en.translation,
  modules: [initReactI18next],
  initOptions: { resources, partialBundledLanguages: false, keySeparator: false }
})
export const LocaleContext = createContext('en')
export const i18n = catalog.i18n
export function setLocale(locale: string) {
  document.documentElement.lang = locale
  const language = locale.startsWith('zh') ? 'zh' : 'en'
  if (i18n.language !== language) void i18n.changeLanguage(language)
}
export function getIntlLocale() { return document.documentElement.lang || 'en' }
export function getTranslationScope() { return getIntlLocale() }
function localized(locale: string, key: string, fallback: string, options?: TOptions) {
  return catalog.translate(key, fallback, { ...options, lng: locale.startsWith('zh') ? 'zh' : 'en' })
}
export function translate(key: string, fallback = '', options?: TOptions) {
  return localized(getIntlLocale(), key, fallback, options)
}
const chineseTranslate = (key: string, fallback = '', options?: TOptions) =>
  localized('zh', key, fallback, options)
export function useTranslate() { return useContext(LocaleContext).startsWith('zh') ? chineseTranslate : translate }
export function useIntlLocale() { return useContext(LocaleContext) }
