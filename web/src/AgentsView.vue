<script setup lang="ts">
import { onMounted, ref } from 'vue'

import AgentPermissions from './AgentPermissions.vue'
import type { AgentSettings } from './agent-permissions'
import { readApi } from './read-api'

const agents = ref<AgentSettings[]>([])
const loading = ref(true)
const error = ref('')

async function load() {
  loading.value = true
  error.value = ''
  try {
    agents.value = (await readApi<{ agents: AgentSettings[] }>('agents')).agents
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : 'Could not load agents.'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="agent-list">
    <p v-if="loading" role="status">Loading agents…</p>
    <section v-else-if="error" class="panel">
      <p class="error" role="alert">{{ error }}</p>
      <button type="button" class="secondary-button" @click="load">Try again</button>
    </section>
    <p v-else-if="agents.length === 0">No agents are registered.</p>
    <template v-else>
      <p>Each run uses its own sandbox. Changes apply when the agent starts a new run.</p>
      <AgentPermissions v-for="agent in agents" :key="agent.agent_id" :agent="agent" />
    </template>
  </div>
</template>
