import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { appMessages } from './locales/app';
import { blockMessages } from './locales/blocks';
import { errorMessages } from './locales/errors';
import { sourceMessages } from './locales/sources';
import { workspaceMessages } from './locales/workspaces';

const messages = {...appMessages, ...blockMessages, ...errorMessages, ...sourceMessages, ...workspaceMessages};
export const DEFAULT_LOCALE = 'zh-CN';
export const LOCALE_STORAGE_KEY = 'oceanpilot.locale';
export type Locale = 'zh-CN' | 'en-US';
export type MessageKey = keyof typeof messages;
export type Params = Record<string, string | number>;
export type Translator = (key: MessageKey, params?: Params) => string;
export function isMessageKey(key: string): key is MessageKey { return Object.hasOwn(messages, key); }
export function translate(locale: Locale, key: MessageKey, params: Params = {}) {
  const text = messages[key]?.[locale === 'zh-CN' ? 1 : 0] ?? messages[key]?.[0] ?? key;
  return text.replace(/\{([\w]+)\}/g, (token, name: string) => Object.hasOwn(params, name) ? String(params[name]) : token);
}

function initialLocale(): Locale {
  try {
    const stored = localStorage.getItem(LOCALE_STORAGE_KEY);
    return stored === 'en-US' || stored === 'zh-CN' ? stored : DEFAULT_LOCALE;
  } catch { return DEFAULT_LOCALE; }
}
type I18n = {locale:Locale; setLocale:(value:Locale)=>void; t:Translator};
const I18nContext = createContext<I18n | null>(null);

export function I18nProvider({children}:{children:ReactNode}) {
  const [locale, setCurrentLocale] = useState<Locale>(initialLocale);
  const setLocale = useCallback((next:Locale)=>{
    try { localStorage.setItem(LOCALE_STORAGE_KEY,next); } catch { /* remains usable without storage */ }
    setCurrentLocale(next);
  },[]);
  const value = useMemo<I18n>(()=>({locale, setLocale, t:(key, params)=>translate(locale,key,params)}),[locale,setLocale]);
  useEffect(()=>{
    document.documentElement.lang = locale;
    document.title = value.t('meta.title');
    document.querySelector('meta[name="description"]')?.setAttribute('content',value.t('meta.description'));
  },[locale,value]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n() {
  const value = useContext(I18nContext);
  if (!value) throw new Error('I18nProvider is missing');
  return value;
}
