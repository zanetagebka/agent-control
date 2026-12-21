import { defineStore } from 'pinia'
import { ref } from 'vue'

import { request, useSession } from './session'

export const useInboxCount = defineStore('inboxCount', () => {
  const count = ref(0)
  let version = 0

  function reset() {
    ++version
    count.value = 0
  }

  function setCount(value: number) {
    const session = useSession()
    if (!session.authenticated) {
      reset()
      return
    }
    ++version
    count.value = value
  }

  async function refresh() {
    const session = useSession()
    if (!session.authenticated) {
      reset()
      return
    }
    const requestVersion = ++version
    try {
      const response = await request('inbox/count')
      if (requestVersion !== version || !session.authenticated) return
      if (response.status === 401) {
        reset()
        return
      }
      if (!response.ok) return
      const payload = await response.json().catch(() => undefined) as { action_required_count?: unknown } | undefined
      if (requestVersion !== version || !session.authenticated) return
      if (typeof payload?.action_required_count === 'number') {
        count.value = payload.action_required_count
      }
    } catch {
      // Keep the last count while the Mac is unreachable.
    }
  }

  return { count, refresh, reset, setCount }
})
