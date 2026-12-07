import { isMessageKey, translate, type Translator } from './i18n';
import type { ResponseBlock } from './block-types';
import type { WriteProposal } from './WriteConfirmation07B';

export interface DataSourceCapabilities { feishu_enabled?: boolean; feishu?: {enabled?: boolean} }
export function supportsFeishu(capabilities?: DataSourceCapabilities) {
  return (capabilities?.feishu_enabled ?? capabilities?.feishu?.enabled) === true;
}

export interface ModelEntry { id: string; provider: string; model: string; verified: boolean }
export interface ModelList { default_model_id: string; models: ModelEntry[] }
export interface SessionSummary {
  id: string; title: string | null; model_id: string; turn_count: number; busy: boolean;
  created_at: string; updated_at: string;
}
export interface SessionTurn {
  prompt: string; response: string; model_id: string; status: string; created_at: string;
}
export interface SessionDetail extends SessionSummary { turns: SessionTurn[] }
export interface ChatResponse {
  session_id: string; model_id: string; status: string; text: string; blocks: ResponseBlock[]; elapsed_ms: number; proposal?: WriteProposal|null;
}
export class ApiError extends Error {
  constructor(message: string, readonly code: string, readonly status: number) { super(message); this.name = 'ApiError'; }
}
// Ensure parallel startup calls in this tab receive the same opaque HttpOnly profile cookie.
let profileReady: Promise<void> | undefined;
function ensureProfile() {
  if (!profileReady) {
    profileReady = fetch('/api/profile', {cache:'no-store',credentials:'same-origin'}).then(response => {
      if (!response.ok) throw new ApiError('', 'profile_setup_failed', response.status);
    }).catch(error => { profileReady = undefined; throw error; });
  }
  return profileReady;
}
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set('Accept', 'application/json');
  if (typeof options.body === 'string' && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  let response: Response;
  try {
    if (path.startsWith('/api/') && path !== '/api/models') await ensureProfile();
    response = await fetch(path, {...options, headers, cache:'no-store', credentials:'same-origin'});
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    if (error instanceof ApiError) throw error;
    throw new ApiError('', 'offline', 0);
  }
  if (response.status === 204) return undefined as T;
  if (!response.headers.get('content-type')?.includes('application/json')) {
    throw new ApiError('', 'offline', response.status);
  }
  const data = await response.json().catch(()=>{ throw new ApiError('', 'response_invalid', response.status); });
  if (!response.ok) throw new ApiError('', typeof data?.error?.code === 'string'
    ? data.error.code : 'request_failed', response.status);
  return data as T;
}
export function postJson<T>(path: string, body: unknown, signal?: AbortSignal) {
  return request<T>(path, {method:'POST', body: JSON.stringify(body), signal});
}
export function errorMessage(error: unknown, t: Translator = (key,params)=>translate('en-US',key,params)) {
  if (!(error instanceof ApiError)) return t('error.generic');
  const key = `error.${error.code}`;
  return t(isMessageKey(key) ? key : 'error.request_failed');
}
