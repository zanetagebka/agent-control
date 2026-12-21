<script setup lang="ts">
import { computed } from 'vue'

import ConnectionStatus from './ConnectionStatus.vue'
import { useSession } from './session'

const session = useSession()
const syncTime = computed(() => session.lastSync?.toLocaleTimeString('en-GB', {
  hour: '2-digit', minute: '2-digit', second: '2-digit',
}) ?? 'Waiting for first check')
</script>

<template>
  <section class="panel">
    <h2>Connection</h2>
    <ConnectionStatus offline-hint="Check Tailscale on your phone and Mac." />
    <dl class="facts">
      <div><dt>Last sync</dt><dd>{{ syncTime }}</dd></div>
    </dl>
    <button type="button" class="secondary-button" :disabled="session.busy" @click="session.synchronize">
      Check connection
    </button>
  </section>
</template>
