<script setup lang="ts">
import { computed } from 'vue'

import { useSession } from './session'

withDefaults(defineProps<{
  offlineHint?: string
}>(), {
  offlineHint: 'Check Tailscale on your phone and Mac.',
})

const session = useSession()

const statusLabel = computed(() => ({
  checking: 'Checking connection',
  connected: 'Connected to your Mac',
  offline: 'Cannot reach your Mac',
  error: 'Server error',
})[session.connection])
</script>

<template>
  <p class="connection-line" role="status">
    <span class="status-dot" :data-connection="session.connection" aria-hidden="true"></span>
    {{ statusLabel }}
  </p>
  <p v-if="session.connection === 'offline'">{{ offlineHint }}</p>
</template>
