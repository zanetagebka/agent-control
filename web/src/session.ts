import { defineStore } from 'pinia'
import { ref } from 'vue'

type Connection = 'checking' | 'connected' | 'offline' | 'error'

export function request(path: string, init?: RequestInit, timeout = 6000): Promise<Response> {
  const timeoutSignal = AbortSignal.timeout(timeout)
  const signal = init?.signal ? AbortSignal.any([init.signal, timeoutSignal]) : timeoutSignal
  return fetch(`/api/v1/${path}`, {
    ...init,
    cache: 'no-store',
    credentials: 'same-origin',
    signal,
  })
}

export const useSession = defineStore('session', () => {
  const authenticated = ref(false)
  const initialized = ref(false)
  const connection = ref<Connection>('checking')
  const lastSync = ref<Date | null>(null)
  const busy = ref(false)
  const message = ref('')
  let version = 0

  function recordStatus(response: Response) {
    if (response.ok || response.status === 401 || response.status === 429) {
      connection.value = 'connected'
      lastSync.value = new Date()
      return
    }
    connection.value = 'error'
  }

  async function synchronize() {
    if (busy.value) return
    const requestVersion = ++version
    try {
      const session = await request('session')
      if (requestVersion !== version) return
      recordStatus(session)
      if (session.status === 401) authenticated.value = false
      if (!session.ok) return
      authenticated.value = true
      const health = await request('health')
      if (requestVersion !== version) return
      recordStatus(health)
      if (health.status === 401) authenticated.value = false
    } catch {
      if (requestVersion === version) connection.value = 'offline'
    } finally {
      if (requestVersion === version) initialized.value = true
    }
  }

  async function changeSession(method: 'POST' | 'DELETE', password?: string, remember = false) {
    if (busy.value) return
    ++version
    busy.value = true
    message.value = ''
    try {
      const response = await request('session', {
        method,
        ...(method === 'POST' && {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password, remember }),
        }),
      })
      recordStatus(response)
      if (response.ok) {
        authenticated.value = method === 'POST'
      } else if (response.status === 401) {
        authenticated.value = false
        if (method === 'POST') message.value = 'Incorrect password.'
      } else if (response.status === 429) {
        message.value = 'Too many sign-in attempts. Wait a moment and try again.'
      } else if (method === 'POST' && response.status === 422) {
        message.value = 'Refresh the page and enter your password again.'
      } else {
        message.value = 'The server rejected the request. Try again.'
      }
    } catch {
      connection.value = 'offline'
      message.value = method === 'POST' ? 'Could not sign in.' : 'Could not sign out.'
    } finally {
      busy.value = false
      initialized.value = true
    }
  }

  function markOffline() {
    ++version
    connection.value = 'offline'
    initialized.value = true
  }

  return { authenticated, initialized, connection, lastSync, busy, message, synchronize, changeSession, markOffline }
})
