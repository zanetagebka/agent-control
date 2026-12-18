import { request, useSession } from './session'

export async function readApi<T>(path: string): Promise<T> {
  let response: Response
  try {
    response = await request(path)
  } catch {
    throw new Error('Cannot reach your Mac. Check Tailscale and try again.')
  }
  if (response.status === 401) {
    void useSession().synchronize()
    throw new Error('Your session expired. Sign in again.')
  }
  if (response.status === 404) throw new Error('This item is no longer available.')
  if (!response.ok) throw new Error('The Mac could not load this information. Try again.')
  return await response.json() as T
}

export function statusLabel(value: string) {
  return value.replaceAll('_', ' ')
}
