import { request, useSession } from './session'

export class ApiError extends Error {
  status?: number
  code?: string
  transport: boolean

  constructor(message: string, options: { status?: number; code?: string; transport?: boolean } = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = options.status
    this.code = options.code
    this.transport = Boolean(options.transport)
  }
}

export function isWriteOutcomeUnknown(failure: unknown): boolean {
  if (!(failure instanceof ApiError)) return true
  if (failure.transport || failure.status === undefined) return true
  return failure.status >= 500 || failure.status === 408 || failure.status === 429
}

export type WriteApiOptions = {
  method?: 'POST' | 'PATCH' | 'DELETE' | 'PUT'
  body?: unknown
  idempotencyKey?: string
  timeout?: number
  signal?: AbortSignal
  fallbackError?: string
  transportError?: string
}

export async function readApi<T>(path: string, options: { signal?: AbortSignal; timeout?: number } = {}): Promise<T> {
  let response: Response
  try {
    response = await request(path, options.signal ? { signal: options.signal } : undefined, options.timeout)
  } catch {
    throw new ApiError('Cannot reach your Mac. Check Tailscale and try again.', { transport: true })
  }
  if (response.status === 401) {
    void useSession().synchronize()
    throw new ApiError('Your session expired. Sign in again.', { status: 401 })
  }
  if (response.status === 404) throw new ApiError('This item is no longer available.', { status: 404 })
  if (!response.ok) throw new ApiError('The Mac could not load this information. Try again.', { status: response.status })
  const data = await response.json().catch(() => undefined) as T | undefined
  if (data === undefined) throw new ApiError('The Mac could not load this information. Try again.', { status: response.status })
  return data
}

export async function writeApi<T = undefined>(path: string, options: WriteApiOptions = {}): Promise<T> {
  const {
    method = 'POST',
    body,
    idempotencyKey,
    timeout = 20_000,
    signal,
    fallbackError = 'Could not save your request.',
    transportError = 'Cannot reach your Mac. Check Tailscale and try again.',
  } = options
  const headers: Record<string, string> = {}
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
  if (body !== undefined) headers['Content-Type'] = 'application/json'

  let response: Response
  try {
    response = await request(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    }, timeout)
  } catch {
    throw new ApiError(transportError, { transport: true })
  }

  if (response.status === 401) {
    void useSession().synchronize()
  }

  if (response.status === 204 || response.status === 205) {
    return undefined as T
  }

  const text = await response.text().catch(() => '')
  let parsed: unknown
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = undefined
    }
  }

  if (!response.ok) {
    const apiError = parsed && typeof parsed === 'object' && 'error' in parsed
      ? (parsed as { error?: { message?: unknown; code?: unknown } }).error
      : undefined
    const message = typeof apiError?.message === 'string' && apiError.message
      ? apiError.message
      : response.status === 401
        ? 'Your session expired. Sign in again.'
        : fallbackError
    const code = typeof apiError?.code === 'string' ? apiError.code : undefined
    throw new ApiError(message, { status: response.status, code })
  }

  return (text ? parsed : undefined) as T
}

export function statusLabel(value: string) {
  return value.replaceAll('_', ' ')
}
