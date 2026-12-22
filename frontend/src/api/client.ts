// The HTTP client of the UI: where the server is, how a call is made and how
// a refused one reads.  Every module of api/ goes through it.
import { t } from '../i18n'

// The app root, so API calls work both directly (http://host:8088/) and behind
// Home Assistant ingress (https://ha-host/api/hassio_ingress/<token>/): the page
// itself is served at the root, so its own URL without file, query and hash is it.
export const apiBase = new URL('.', document.baseURI).href.replace(/\/$/, '')

/** What the server says about a refused call (FastAPI's `detail`): a
 *  sentence, a list of problems (`{ errors: [...] }`, a refused config change
 *  or import) or the request's validation errors (`[{ msg, loc }]`). */
export interface ParsedDetail {
  /** The problems, one per entry; empty when the answer names none. */
  errors: string[]
  /** `detail` itself (the report of a refused import carries more than its errors). */
  detail: unknown
}

/** The problems in an error answer's body (parsed JSON, or its text). */
export function parseDetail(body: unknown): ParsedDetail {
  let parsed = body
  if (typeof body === 'string') {
    try { parsed = JSON.parse(body) } catch { parsed = null }
  }
  const detail = parsed && typeof parsed === 'object' && 'detail' in parsed
    ? (parsed as { detail: unknown }).detail : undefined
  const texts = (list: unknown[]) => list
    .map(e => (typeof e === 'string' ? e : e && typeof e === 'object' && 'msg' in e ? String((e as { msg: unknown }).msg) : ''))
    .filter(Boolean)
  if (typeof detail === 'string') return { errors: detail ? [detail] : [], detail }
  if (Array.isArray(detail)) return { errors: texts(detail), detail }
  if (detail && typeof detail === 'object' && Array.isArray((detail as { errors?: unknown }).errors)) {
    return { errors: texts((detail as { errors: unknown[] }).errors), detail }
  }
  return { errors: [], detail }
}

/** A call the server refused (or that did not reach it: status 0).
 *  `message` is what to show: the server's problems, else "404 Not Found". */
export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown
  readonly errors: string[]

  constructor(status: number, statusText: string, body?: unknown) {
    const { errors, detail } = parseDetail(body)
    const list = errors.length ? errors : [`${status} ${statusText}`.trim()]
    super(list.join(' · '))
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.errors = list
  }

  static async from(res: Response): Promise<ApiError> {
    return new ApiError(res.status, res.statusText, await res.text().catch(() => ''))
  }
}

/** An error as text for the page: an ApiError's problems, any other error's message. */
export function readableError(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** A JSON call; a refused one throws an ApiError. */
export async function call<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(apiBase + url, options)
  if (!res.ok) throw await ApiError.from(res)
  return res.json() as Promise<T>
}

/** A call that answers with a file: `{ blob, disposition }`. */
export async function download(url: string, options?: RequestInit): Promise<{ blob: Blob, disposition: string | null }> {
  const res = await fetch(apiBase + url, options)
  if (!res.ok) throw await ApiError.from(res)
  return { blob: await res.blob(), disposition: res.headers.get('Content-Disposition') }
}

export const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

/** The answer of a call that reports problems as a list instead of throwing. */
export type ConfigResult<T = object> =
  | ({ ok: true, errors: string[], status?: undefined } & T)
  | ({ ok: false, errors: string[], status?: number } & Partial<T>)

/** Configuration calls report validation problems as a list, so they resolve
 *  to `{ ok, errors, ...body }` instead of throwing on 4xx. */
export async function configCall<T = object>(url: string, options?: RequestInit): Promise<ConfigResult<T>> {
  let res: Response
  try {
    res = await fetch(apiBase + url, options)
  } catch (e) {
    return { ok: false, errors: [t('shell.errors.notReachableBecause', { reason: readableError(e) })] } as ConfigResult<T>
  }
  let body: unknown = null
  try { body = await res.json() } catch { /* empty or non-JSON body */ }
  if (res.ok) return { ok: true, errors: [], ...((body ?? {}) as T) }
  return { ok: false, status: res.status, errors: new ApiError(res.status, res.statusText, body).errors } as ConfigResult<T>
}
