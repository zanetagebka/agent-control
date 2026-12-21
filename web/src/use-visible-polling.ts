import { onMounted, onUnmounted } from 'vue'

export type VisiblePollingOptions = {
  intervalMs: number
  enabled?: () => boolean
  onMount?: () => void
  onTick?: () => void
  onVisible?: () => void
}

export function useVisiblePolling(options: VisiblePollingOptions) {
  let timer: number | undefined

  function isEnabled() {
    return options.enabled ? options.enabled() : true
  }

  function handleVisibility() {
    if (document.visibilityState === 'visible' && isEnabled()) {
      options.onVisible?.()
    }
  }

  function handleTick() {
    if (document.visibilityState === 'visible' && isEnabled()) {
      options.onTick?.()
    }
  }

  onMounted(() => {
    if (isEnabled()) options.onMount?.()
    if (options.onVisible) {
      document.addEventListener('visibilitychange', handleVisibility)
    }
    if (options.onTick && options.intervalMs > 0) {
      timer = window.setInterval(handleTick, options.intervalMs)
    }
  })

  onUnmounted(() => {
    if (timer !== undefined) window.clearInterval(timer)
    if (options.onVisible) {
      document.removeEventListener('visibilitychange', handleVisibility)
    }
  })
}
